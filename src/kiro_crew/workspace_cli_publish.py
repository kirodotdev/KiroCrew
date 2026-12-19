"""Read and replace a workspace ``cli.json`` that may be a person's own project settings.

The effort and Tool Search overlay (``providers/acp_cli_overlay.py``) and native skill
projection (``acp/skill_projection_parts``) merge Kiro Crew's keys into
``<work_dir>/.kiro/settings/cli.json`` under the shared settings lock, and the file
can be the person's own: checked in, linked from their dotfiles, shared with a group.
:func:`read_settings` is the overlay's read and :func:`publish` the replacement both
use, so the file comes back the way it was in everything but its content:

* it is read through the credential gate, as projection's own read is: a name that
  resolves to a protected file (a link into ``~/.aws``) is neither read nor replaced
  (:class:`CliJsonRefused`);
* a link at the name, or anything that is not a regular file, is left as it is
  (:class:`CliJsonNotReplaceable`): a replacement would detach the name from its target;
* the permission bits and ACL are carried before any content is written (the macOS
  extended ACL and the Windows DACL too), and a staged file whose owner or group is
  not the replaced file's is not renamed (a setgid folder hands its own group);
* a file saved after its writer's :func:`snapshot`, checked once more when the
  replacement is staged, is not replaced, nor is one created where none was
  (:class:`CliJsonChanged`). A save that lands between that last check and the
  rename is still lost: no platform offers a portable rename that replaces only the
  file checked.

On POSIX the settings folder is pinned, the replaced file is opened relative to it
without following a link or blocking, and the replacement is renamed through it;
Windows replaces by name. Every error is an ``OSError``.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kiro_crew import pinned_fs, platform_compat
from kiro_crew.atomic_write import (
    atomic_write,
    open_access_control_source,
    pinned_parent_replace_supported,
)
from kiro_crew.bounded_read import NotRegularFileError, bounded_read_fd
from kiro_crew.owner_only_files import is_owner_only_target

#: What was at the name: device, inode, size, the modification and change times, and a
#: digest of the content. The digest is what tells an in-place save of the same size
#: from no save at all: the kernel stamps times at a coarse tick, so two writes a few
#: milliseconds apart can leave the other five equal.
Identity = tuple[int, int, int, int, int, str]

#: The largest file a digest is taken of. A settings file is kilobytes, and the
#: overlay neither reads nor rewrites one past this size; a larger file is identified
#: by its size and times only, so taking its identity reads none of it.
_DIGEST_LIMIT = 1024 * 1024


class CliJsonNotReplaceable(OSError):
    """The file is one a replacement would change other than in content; it is left as it is."""


class CliJsonRefused(CliJsonNotReplaceable):
    """The name resolves to a file the credential gate refuses: it is neither read nor replaced."""


class CliJsonChanged(OSError):
    """The file is not the one its writer read: another program saved it in between."""


def _gate(path: Path) -> str:
    """*path*'s canonical name once the credential gate admits it.

    Raises ``FileNotFoundError`` when nothing is at the name, else :class:`CliJsonRefused`.
    """
    # Imported here, as ``agent_sdk/project_mcp_holds`` does: the gate's module is large.
    from kiro_crew.hooks import validate_file_path

    name = os.fspath(path)
    canonical = validate_file_path(name)
    if canonical is not None:
        return canonical
    if not os.path.lexists(name):
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), name)
    raise CliJsonRefused(f"{path} resolves to a file Kiro Crew does not read; it is left unchanged")


def _opened_is_admitted(fd: int, canonical: str) -> bool:
    """Whether *fd* is the file the gate admitted, by the kernel's own path for it."""
    from kiro_crew.hooks import _opened_file_matches_validated_path

    return _opened_file_matches_validated_path(fd, canonical)


def read_settings(path: Path, limit: int) -> bytes:
    """At most *limit* bytes of the settings file at *path*, read through the credential gate.

    Opened non-blocking and without following a link at the final name, so a FIFO
    cannot park the caller and a link planted after the check is not followed. Raises
    ``FileNotFoundError``, ``NotRegularFileError`` for a FIFO, device or folder,
    :class:`CliJsonRefused`, and any other ``OSError`` of the read. Blocking.
    """
    canonical = _gate(path)
    try:
        fd = platform_compat.open_file_no_reparse(canonical, nonblocking=True)
    except IsADirectoryError as exc:
        raise NotRegularFileError(f"{path} is not a regular file") from exc
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NotRegularFileError(f"{path} is not a regular file")
        if not _opened_is_admitted(fd, canonical):
            raise CliJsonRefused(f"{path} changed under its check; it is left unchanged")
        return bounded_read_fd(fd, limit)
    finally:
        os.close(fd)


def _identity(info: os.stat_result, digest: str) -> Identity:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest)


def _content_digest(info: os.stat_result, read: Callable[[], bytes]) -> str:
    """The digest of the regular file *info* describes, read with *read*, or ``""``.

    ``""`` for anything that is not a regular file, a file past :data:`_DIGEST_LIMIT`
    (not read at all) and one that does not read, the gate's refusal included.
    """
    if not stat.S_ISREG(info.st_mode) or info.st_size > _DIGEST_LIMIT:
        return ""
    try:
        return hashlib.sha256(read()).hexdigest()
    except OSError:
        return ""


def _digest(path: Path, info: os.stat_result, source: int | None) -> str:
    """The digest of the file at *path*, from the replaced file's descriptor when there is one."""
    if source is None:
        return _content_digest(info, lambda: read_settings(path, _DIGEST_LIMIT + 1))

    def read() -> bytes:
        os.lseek(source, 0, os.SEEK_SET)
        return bounded_read_fd(source, _DIGEST_LIMIT + 1)

    return _content_digest(info, read)


def snapshot(path: Path) -> Identity | None:
    """What is at *path* now, taken BEFORE a writer reads it; ``None`` when nothing is.

    Taken first, so a save that lands between this and the read makes :func:`publish`
    refuse rather than pass. Blocking: it reads the file, through the credential gate.
    """
    try:
        named = os.lstat(path)
    except FileNotFoundError:
        return None
    return _identity(named, _digest(path, named, None))


def publish(
    path: Path,
    text: str,
    *,
    expected: Identity | None,
    write: Callable[..., Any] = atomic_write,
) -> None:
    """Replace *path* with *text*, or create it, keeping what the file it replaces had.

    *expected* is the :func:`snapshot` the writer took before it read; ``None`` means
    it read the file as absent. *write* is the ``atomic_write`` to publish with, so a
    caller's own patch seam for it still holds. Raises :class:`CliJsonNotReplaceable`
    (:class:`CliJsonRefused` among them) and :class:`CliJsonChanged`, and any other
    ``OSError`` of the write.
    """
    try:
        named = os.lstat(path)
    except FileNotFoundError:
        if expected is not None:
            raise CliJsonChanged(f"{path} was removed after it was read; it is not recreated")
        # Atomic, so readers never see a partial file; one an editor creates first stays.
        write(path, text, newline="", on_staged=lambda _fd: _check_still_absent(path))
        return
    if platform_compat.is_link_or_junction(path) or not stat.S_ISREG(named.st_mode):
        raise CliJsonNotReplaceable(f"{path} is not a regular file; it is left unchanged")
    if expected is None or _identity(named, expected[5])[:5] != expected[:5]:
        raise CliJsonChanged(f"{path} changed after it was read; it is left unchanged")
    canonical = _gate(path)
    dir_fd = _pin_folder(path)
    source: int | None = None
    try:
        source = _open_replaced(path, dir_fd)
        held = os.fstat(source) if source is not None else named
        if not stat.S_ISREG(held.st_mode):
            raise CliJsonNotReplaceable(f"{path} is not a regular file; it is left unchanged")
        if source is not None and not _opened_is_admitted(source, canonical):
            raise CliJsonRefused(f"{path} changed under its check; it is left unchanged")
        if _identity(held, _digest(path, held, source)) != expected:
            raise CliJsonChanged(f"{path} changed after it was read; it is left unchanged")
        opened = source

        def staged(fd: int) -> None:
            _check_staged_ownership(path, held, fd)
            # The last look before the rename, so a save made while staging stays.
            _check_unchanged(path, expected, opened, dir_fd)

        write(
            path,
            text,
            newline="",
            mode=None if is_owner_only_target(path) else stat.S_IMODE(held.st_mode),
            preserve_access_control_from=source,
            parent_dir_fd=dir_fd,
            preserve_windows_dacl=True,
            on_staged=staged,
        )
    finally:
        for fd in (source, dir_fd):
            if fd is not None:
                os.close(fd)


def _check_still_absent(path: Path) -> None:
    if os.path.lexists(path):
        raise CliJsonChanged(f"{path} was created after it was read as absent; it is left as is")


def _check_unchanged(
    path: Path, expected: Identity, source: int | None, dir_fd: int | None
) -> None:
    """Refuse unless the file at *path* is still the one *expected* names."""
    try:
        if dir_fd is not None:
            now = os.stat(path.name, dir_fd=dir_fd, follow_symlinks=False)
        else:
            now = os.lstat(path)
    except FileNotFoundError:
        raise CliJsonChanged(f"{path} was removed while it was replaced; it is left as is")
    if _identity(now, expected[5])[:5] != expected[:5] or _digest(path, now, source) != expected[5]:
        raise CliJsonChanged(f"{path} changed while it was replaced; it is left unchanged")


def _pin_folder(path: Path) -> int | None:
    """A descriptor for *path*'s folder, walked one component at a time; ``None`` on Windows."""
    if not (pinned_fs.supports_pinned_walk() and pinned_parent_replace_supported()):
        return None
    return pinned_fs.pin_parent(
        os.path.realpath(path.parent), what="workspace CLI settings folder", refusal=OSError
    )


def _open_replaced(path: Path, dir_fd: int | None) -> int | None:
    """The replaced file's descriptor for the carry, or ``None`` where there is nothing to carry.

    Relative to *dir_fd*, without following a link and non-blocking, so a FIFO swapped
    in at the name cannot park the write in ``open``.
    """
    if dir_fd is None:
        return open_access_control_source(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
    return os.open(path.name, flags, dir_fd=dir_fd)


def _check_staged_ownership(path: Path, held: os.stat_result, fd: int) -> None:
    """Refuse a staged replacement whose owner or group is not *held*'s (the write is undone).

    A new file's group is the folder's in a setgid folder (and on macOS), else this
    process's, which can hand a group a file it could not read. Nothing to check where
    files have no POSIX owner (Windows).
    """
    if getattr(os, "geteuid", None) is None:
        return
    staged = os.fstat(fd)
    if (staged.st_uid, staged.st_gid) != (held.st_uid, held.st_gid):
        raise CliJsonNotReplaceable(
            f"{path} would lose its owner or group if replaced; it is left unchanged"
        )
