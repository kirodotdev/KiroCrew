"""Put a restored ``config.json`` in place without a moment when the name holds no whole file.

A load that finds no ``config.json`` starts with defaults and no Bots, and a **Replace** import
runs inside the gateway, which can load at any time. So these two documents are not moved aside
and then copied in, as the other core files are (:mod:`kiro_crew.snapshot_restore_files`): the old
one is copied to the backup folder, and one rename puts the new one over it. The rollback puts the
old one back the same way. A process killed at any step leaves the old file or the new one.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

from kiro_crew import macos_acl, pinned_fs, platform_compat, windows_acl
from kiro_crew.atomic_write import (
    atomic_write,
    fsync_dir,
    fsync_open_dir,
    rename_with_retry,
    replace_with_retry,
)
from kiro_crew.config import loosening_provenance

#: The documents that never leave their name.
NEVER_ABSENT = frozenset({loosening_provenance.LEAF_CONFIG, loosening_provenance.LEAF_CONFIG_LOCAL})


@contextlib.contextmanager
def _no_other_save(live: Path) -> Iterator[None]:
    """Hold the config lock, so no save lands between the copy of the old file and the rename."""
    from kiro_crew.config.loader_document import _config_write_lock, _lock_target

    # A save locks beside the file a link leads to, and beside *live* once a file has replaced
    # the link: both are held. No save can land in a folder this account may not write, and a
    # folder that is not there may be on a disk that is not mounted: no lock file is made there.
    target = _lock_target(live)
    also = target != live and os.access(target.parent, os.W_OK)
    with _config_write_lock(live):
        with contextlib.suppress(OSError):
            # The lock file can be a link too, and one file is not locked twice.
            also = also and not os.path.samefile(f"{live}.lock", f"{target}.lock")
        with _config_write_lock(target) if also else contextlib.nullcontext():
            yield


def _found(name: str, dir_fd: int | None) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _identity(found: os.stat_result | None) -> tuple[int, int, int, int] | None:
    if found is None:
        return None
    return (found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns)


def _is_folder_link(found: os.stat_result) -> bool:
    """A Windows junction or folder link: no settings are read through it, and no rename
    puts a file over it."""
    attributes = getattr(found, "st_file_attributes", 0)
    wanted = getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0) | getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
    )
    return bool(wanted) and attributes & wanted == wanted


def _open(name: str, dir_fd: int | None) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    return os.open(name, flags | getattr(os, "O_BINARY", 0), dir_fd=dir_fd)


def _content(name: str, dir_fd: int | None) -> bytes:
    with os.fdopen(_open(name, dir_fd), "rb") as handle:
        return handle.read()


def _write(
    name: str,
    dir_fd: int | None,
    content: bytes,
    *,
    before_rename: Callable[[], None] | None = None,
) -> None:
    """Write an owner-only file by one rename. Its bytes are on the disk before the rename."""
    staged = None if before_rename is None else lambda _fd: before_rename()
    if dir_fd is None:
        atomic_write(name, content, fsync=True, restrict_to_owner=True, on_staged=staged)
    else:
        atomic_write(name, content, fsync=True, mode=0o600, parent_dir_fd=dir_fd, on_staged=staged)


def install_settings_file(
    live: Path,
    saved: Path,
    content: bytes,
    *,
    fds: tuple[int, int] | None,
    fill: bool,
    reached: Callable[[], None],
) -> None:
    """Save the file at *live* as *saved*, then rename a file with *content* over it.

    *fds* are the descriptors of the two folders, or ``None`` where the platform pins none.
    With *fill* a file already there is kept. *reached* is called right before the rename, the
    only step that changes *live*: until then a failure leaves nothing to undo.
    """
    live_fd, saved_fd = fds or (None, None)
    live_name = live.name if fds else str(live)
    saved_name = saved.name if fds else str(saved)

    def save_old() -> None:
        before = _found(live_name, live_fd)
        copied: bytes | None = None
        if before is not None:
            if _is_folder_link(before):
                shutil.move(live_name, saved_name)
                reached()  # not before: a move that failed saved nothing to put back
                before = None
            elif stat.S_ISLNK(before.st_mode) or stat.S_ISREG(before.st_mode):
                try:
                    copied = _save_old(live_name, saved_name, before, live_fd, saved_fd)
                    _sync_folder(saved_fd, saved.parent)
                    _sync_folder(live_fd, live.parent)  # it holds the name of the backup folder
                except OSError as exc:
                    raise pinned_fs.PinnedPathRefusal(
                        f"refusing to restore {live.name!r}: the one in the data home could not be "
                        f"saved first ({exc}). Move it to another folder and re-run."
                    ) from exc
            else:
                raise pinned_fs.PinnedPathRefusal(
                    f"refusing to restore {live.name!r}: what has that name in the data home is "
                    "not a file. Move it away and re-run."
                )
        # The bytes too: a disk with coarse times shows an edit of the same length as no edit.
        if _identity(_found(live_name, live_fd)) != _identity(before) or (
            copied is not None and _content(live_name, live_fd) != copied
        ):
            raise pinned_fs.PinnedPathRefusal(
                f"refusing to restore {live.name!r}: another program wrote it while the restore "
                "was running, and what it wrote is kept. Stop that program and re-run."
            )
        reached()

    def save_old_or_undo() -> None:
        try:
            save_old()
        except BaseException:
            _drop_second_name(live_name, saved_name, live_fd, saved_fd)
            raise

    with _no_other_save(live):
        if fill:
            if _found(live_name, live_fd) is not None:
                return
            _write(saved_name, saved_fd, content)
            if not _publish_new(saved_name, saved_fd, live_name, live_fd):
                return
            reached()
        else:
            # Saved once the new file is staged, so a disk with no room for both still takes a
            # second name for the old one.
            _write(live_name, live_fd, content, before_rename=save_old_or_undo)
        loosening_provenance.endorse_installed(live, content)


def _publish_new(staged: str, staged_fd: int | None, live: str, live_fd: int | None) -> bool:
    """Move *staged* to *live* unless something has that name by now: False, and it is kept."""
    try:
        if platform_compat.IS_WINDOWS:
            rename_with_retry(staged, live)  # Windows never renames over a file
            return True
        try:
            # Without descriptors both paths are absolute, so the -1 is never looked at.
            platform_compat.rename_noreplace(
                staged,
                live,
                src_dir_fd=-1 if staged_fd is None else staged_fd,
                dst_dir_fd=-1 if live_fd is None else live_fd,
            )
        except NotImplementedError:
            os.link(staged, live, src_dir_fd=staged_fd, dst_dir_fd=live_fd)
        return True
    except FileExistsError:
        return False
    except OSError as exc:
        name = os.path.basename(live)
        raise pinned_fs.PinnedPathRefusal(
            f"refusing to restore {name!r}: this disk cannot add it without the risk of replacing "
            f"one that another program makes meanwhile ({exc}). Restore the settings too "
            "(`--include-config`) and re-run."
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(staged, dir_fd=staged_fd)


def _sync_folder(dir_fd: int | None, path: Path) -> None:
    if dir_fd is None:
        fsync_dir(path)
    else:
        fsync_open_dir(dir_fd, path)


def _save_old(
    live: str, saved: str, found: os.stat_result, live_fd: int | None, saved_fd: int | None
) -> bytes | None:
    """Give the backup folder the old file, while *live* keeps it too. The bytes, if copied."""
    name = os.path.basename(live)
    if stat.S_ISLNK(found.st_mode):
        print(f"⚠️  Saving the link at {name} itself in the backup, not the file it leads to.")
        os.symlink(os.readlink(live, dir_fd=live_fd), saved, dir_fd=saved_fd)
        return None
    if found.st_nlink == 1 and _is_private(found):
        with contextlib.suppress(OSError):
            _end_inherited_access(saved, saved_fd)
            return _copy_old(live, saved, found, live_fd, saved_fd)
    # Shared with other accounts, unreadable, a file that has two names already, or no room for a
    # copy: a second name for the file itself changes nobody's access and needs no room. Only
    # then, because a process killed before the rename leaves both names, and a snapshot does not
    # carry a file that has two. A shared file that takes no second name is refused, never copied.
    os.link(live, saved, src_dir_fd=live_fd, dst_dir_fd=saved_fd)
    return None


def _end_inherited_access(saved: str, saved_fd: int | None) -> None:
    """On macOS a new file takes read grants from its folder, whatever its mode: end them there."""
    if not platform_compat.IS_MACOS:
        return
    fd = os.open(os.path.dirname(saved), os.O_RDONLY) if saved_fd is None else os.dup(saved_fd)
    try:
        if macos_acl.has_extended_acl(fd):
            macos_acl.clear_extended_acl(fd)
    finally:
        os.close(fd)


def _drop_second_name(live: str, saved: str, live_fd: int | None, saved_fd: int | None) -> None:
    """After a refusal *live* stays, with one name: a snapshot carries no file that has two."""
    with contextlib.suppress(OSError):
        kept = os.stat(live, dir_fd=live_fd, follow_symlinks=False)
        if os.path.samestat(kept, os.stat(saved, dir_fd=saved_fd, follow_symlinks=False)):
            os.unlink(saved, dir_fd=saved_fd)


def _is_private(found: os.stat_result) -> bool:
    """Only this account has access, so a copy has no group, owner or access list to get wrong.

    With no group bits, a POSIX access list grants nothing either. Windows has no mode to ask:
    there the copy takes the access list of the old file.
    """
    if platform_compat.IS_WINDOWS:
        return True
    return (
        found.st_uid == platform_compat.effective_uid() and not stat.S_IMODE(found.st_mode) & 0o077
    )


def _copy_old_on_windows(live: str, saved: str, found: os.stat_result) -> bytes:
    content = _content(live, None)
    dacl = windows_acl.read_carried_dacl(live) if sys.platform == "win32" else None
    # Locked to its owner while still empty: a file takes the access list of its folder.
    _write(saved, None, content)
    try:
        if dacl is not None:
            windows_acl.apply_carried_dacl(saved, dacl)
        if not found.st_mode & stat.S_IWRITE:
            os.chmod(saved, stat.S_IREAD)
    except OSError:
        os.unlink(saved)
        raise
    return content


def _copy_old(
    live: str, saved: str, found: os.stat_result, live_fd: int | None, saved_fd: int | None
) -> bytes:
    if platform_compat.IS_WINDOWS:
        return _copy_old_on_windows(live, saved, found)
    fd = _open(live, live_fd)
    try:
        with os.fdopen(fd, "rb", closefd=False) as handle:
            content = handle.read()
        atomic_write(
            saved,
            content,
            fsync=True,
            mode=stat.S_IMODE(found.st_mode),
            preserve_access_control_from=fd,
            parent_dir_fd=saved_fd,
        )
        return content
    finally:
        os.close(fd)


def _says_the_same(live: Path, saved: Path) -> bool:
    try:
        return os.path.samefile(live, saved) or _content(str(live), None) == _content(
            str(saved), None
        )
    except OSError:
        return False


def _keep(live: Path, kept: Path) -> None:
    try:
        try:
            os.link(live, kept)
        except OSError:
            _write(str(kept), None, _content(str(live), None))
    except OSError as exc:
        # The old file goes back all the same: a full disk is a common reason to be here.
        print(f"⚠️  Could not keep the {live.name} that the old one replaces ({exc})")


def put_back_settings_file(saved: Path, live: Path) -> None:
    """Rename *saved*, the old file or link, over what the failed restore put at *live*.

    With nothing saved there was no file before, so *live* goes. What it holds can be a save the
    owner made after the restore put it there, so it is kept in the backup folder either way.
    """
    with _no_other_save(live):
        now = _found(str(live), None)
        old = _found(str(saved), None)
        if now is not None and stat.S_ISREG(now.st_mode) and not _says_the_same(live, saved):
            kept = saved.with_name(f"{saved.name}.replaced")
            if old is None:
                replace_with_retry(live, kept)
            else:
                _keep(live, kept)
            if kept.exists():
                print(f"  The {live.name} it replaces, with any change since, is kept as {kept}")
        if old is None:
            return
        if _is_folder_link(old):
            live.unlink(missing_ok=True)  # Windows renames no junction or folder link over a file
        replace_with_retry(saved, live)
        # Still there only when both names are one file, where a rename does nothing.
        saved.unlink(missing_ok=True)
