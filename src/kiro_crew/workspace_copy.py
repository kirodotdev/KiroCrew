"""Copy a workspace folder (``--copy-from``, dashboard create) without walking a junction,
making each link after the tree with its own type; what cannot come across is named."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
from pathlib import Path
from typing import Callable, Iterator

from kiro_crew import platform_compat

_Ignore = Callable[[str, list[str]], set[str]]
_ERROR_PRIVILEGE_NOT_HELD = 1314  # os.symlink without SeCreateSymbolicLinkPrivilege
_ERROR_INVALID_PARAMETER = 87  # a Windows before 10 1703 refusing the unprivileged flag
_SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE = 0x2
_FILE_ATTRIBUTE_DIRECTORY = getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0x10)
# copytree lets a Windows folder metadata error pass the same way (each carries a winerror).
_FOLDER_TIME_ERRORS: tuple[type[OSError], ...] = (OSError,) if platform_compat.IS_WINDOWS else ()
_BLOCKING_FLAGS = getattr(stat, "UF_IMMUTABLE", 0) | getattr(stat, "UF_APPEND", 0)
# The errno values shutil.copystat lets pass for one xattr (the first three for the list) or a flag.
_XATTR_SKIP = (errno.ENOTSUP, errno.ENODATA, errno.EINVAL, errno.EPERM, errno.EACCES)
_FLAG_SKIP = (errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP))


@contextlib.contextmanager
def _ignoring(codes: tuple[int, ...]) -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        if exc.errno not in codes:
            raise


def _link_xattrs(path: str) -> list[tuple[str, bytes]]:
    """The link's own extended attributes, read as ``shutil.copystat`` reads them."""
    values: list[tuple[str, bytes]] = []
    if hasattr(os, "listxattr"):
        with _ignoring(_XATTR_SKIP[:3]):
            for name in os.listxattr(path, follow_symlinks=False):
                with _ignoring(_XATTR_SKIP):
                    values.append((name, os.getxattr(path, name, follow_symlinks=False)))
    return values


def _is_directory_link(path: str) -> bool:
    """Whether the link at *path* is a Windows directory link (elsewhere the type is unused)."""
    return bool(getattr(os.lstat(path), "st_file_attributes", 0) & _FILE_ATTRIBUTE_DIRECTORY)


def _names_a_folder_now(linkto: str, target: str) -> bool:  # pragma: no cover - Windows
    """Whether CPython's Windows ``os.symlink`` would make a directory link for *linkto* at
    *target* whatever it is told: it does when the name, read beside *target* without
    following a link (``GetFileAttributesW``), carries the directory attribute."""
    try:
        return _is_directory_link(os.path.join(os.path.dirname(target), linkto))
    except OSError:
        return False


def _make_file_link_on_windows(linkto: str, target: str) -> None:  # pragma: no cover - Windows
    """``CreateSymbolicLinkW`` asked for a file link, as ``os.symlink`` asks it (unprivileged
    first; without that flag on a Windows that refuses it), raising its error the same way."""
    import ctypes  # Windows only: the caller checks the platform
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    create = kernel32.CreateSymbolicLinkW
    create.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD)
    create.restype = wintypes.BOOLEAN
    for flags in (_SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE, 0):
        if create(target, linkto, flags):
            return
        code = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
        if code != _ERROR_INVALID_PARAMETER or not flags:
            raise ctypes.WinError(code)  # type: ignore[attr-defined,unused-ignore]


def _symlink(linkto: str, target: str, is_dir: bool) -> None:
    """``os.symlink`` with the walk's recorded type. CPython's Windows ``os.symlink`` makes a
    directory link whenever the name it points at is a folder now, so a recorded file link
    whose target copytree has just made a folder is created through the API directly."""
    if platform_compat.IS_WINDOWS and not is_dir and _names_a_folder_now(linkto, target):
        _make_file_link_on_windows(linkto, target)
    else:
        os.symlink(linkto, target, is_dir)


def _make_link(link: tuple[str, str, bool, os.stat_result, list], dst: Path, relative: str) -> None:
    """Make the link at *relative* in *dst* with the walk's metadata as copystat applies it;
    nothing is read from the source again (a swapped name could steer it). copytree has already
    given each folder its final mode and flags, so each folder from *dst* down is opened for the
    owner meanwhile (search; write on the link's own; immutable and append lifted)."""
    _, linkto, is_dir, info, xattrs = link
    target, opened = os.path.join(dst, relative), list[tuple[str, os.stat_result, int]]()
    try:
        for folder in reversed(Path(relative).parents):  # top down, the link's own folder last
            want = stat.S_IXUSR | (stat.S_IWUSR if folder == Path(relative).parent else 0)
            before = os.stat(path := os.fspath(Path(dst, folder)))
            held = getattr(before, "st_flags", 0) & _BLOCKING_FLAGS
            if held or ~before.st_mode & want:
                opened.append((path, before, held))
                if held:
                    os.chflags(path, before.st_flags & ~held)  # type: ignore[attr-defined,unused-ignore]
                os.chmod(path, stat.S_IMODE(before.st_mode) | want)
        _symlink(linkto, target, is_dir)
        no_follow = os.supports_follow_symlinks
        if os.utime in no_follow:
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns), follow_symlinks=False)
        for name, value in xattrs:
            with _ignoring(_XATTR_SKIP):
                os.setxattr(target, name, value, follow_symlinks=False)
        if os.chmod in no_follow:
            with contextlib.suppress(NotImplementedError):  # as copystat: no lchmod after all
                os.chmod(target, stat.S_IMODE(info.st_mode), follow_symlinks=False)
        if getattr(info, "st_flags", 0) and getattr(os, "chflags", None) in no_follow:
            with _ignoring(_FLAG_SKIP):
                os.chflags(target, info.st_flags, follow_symlinks=False)  # type: ignore[attr-defined,unused-ignore]
        with contextlib.suppress(*_FOLDER_TIME_ERRORS):
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    finally:
        for path, before, held in reversed(opened):  # each mode back before its flags
            os.chmod(path, stat.S_IMODE(before.st_mode))
            if held:
                os.chflags(path, before.st_flags)  # type: ignore[attr-defined,unused-ignore]


def left_out_line(relative: str, kind: str) -> str:
    """The sentence that names one entry :func:`copy_workspace_tree` left out."""
    why = "a directory junction" if kind == "junction" else "a link this account cannot create"
    return f"left {relative!r} out of the copy ({why})"


def copy_workspace_tree(src: Path, dst: Path, *, ignore: _Ignore | None) -> list[tuple[str, str]]:
    """``copytree(src, dst, symlinks=True, ignore=ignore)``, links apart; returns ``(path
    relative to src, "junction" | "link")`` per entry left out. Other link errors raise."""
    links: list[tuple[str, str, bool, os.stat_result, list]] = []
    left_out: list[tuple[str, str]] = []
    errors: list[tuple[str, str, str]] = []

    def _ignore(directory: str, names: list[str]) -> set[str]:
        skip = set(ignore(directory, names)) if ignore is not None else set()
        for name in [n for n in names if n not in skip]:
            path = os.path.join(directory, name)
            if os.path.islink(path):
                skip.add(name)
                try:
                    info, linkto = os.lstat(path), os.readlink(path)
                    links.append((path, linkto, _is_directory_link(path), info, _link_xattrs(path)))
                except OSError as exc:
                    errors.append((path, os.path.join(dst, os.path.relpath(path, src)), str(exc)))
            elif platform_compat.is_link_or_junction(path):
                left_out.append((Path(os.path.relpath(path, src)).as_posix(), "junction"))
                skip.add(name)
        return skip

    shutil.copytree(src, dst, symlinks=True, ignore=_ignore)
    for link in links:
        target = os.path.join(dst, relative := os.path.relpath(link[0], src))
        try:
            _make_link(link, dst, relative)
        except OSError as exc:
            if getattr(exc, "winerror", None) == _ERROR_PRIVILEGE_NOT_HELD:
                left_out.append((Path(relative).as_posix(), "link"))
            else:
                errors.append((link[0], target, str(exc)))
    if errors:
        raise shutil.Error(errors)
    return left_out
