"""Copy a workspace folder (``--copy-from``, dashboard create) without walking a junction,
making each link as its folder is copied, with its own type; what cannot come across is named."""

from __future__ import annotations

import contextlib
import errno
import importlib
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Callable, Iterator

from kiro_crew import platform_compat

_Ignore = Callable[[str, list[str]], set[str]]
_LEFT_OUT_NAMED = 200  # entries named one by one; the rest are only counted
_ERROR_PRIVILEGE_NOT_HELD = 1314  # os.symlink without SeCreateSymbolicLinkPrivilege
_ERROR_INVALID_PARAMETER = 87  # a Windows before 10 1703 refusing the unprivileged flag
_SYMBOLIC_LINK_FLAG_ALLOW_UNPRIVILEGED_CREATE = 0x2
_FILE_ATTRIBUTE_DIRECTORY = getattr(stat, "FILE_ATTRIBUTE_DIRECTORY", 0x10)
# The errno values shutil.copystat lets pass for one xattr (the first three for the list) or a flag.
_XATTR_SKIP = (errno.ENOTSUP, errno.ENODATA, errno.EINVAL, errno.EPERM, errno.EACCES)
_FLAG_SKIP = (errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP))
_ERROR_ACCESS_DENIED = 5
_FAST_COPY_CHUNK = 1 << 30
_SENDFILE_TO_A_FILE = sys.platform.startswith("linux")  # as shutil: elsewhere it wants a socket
try:  # Windows, Python 3.12+: the native copy shutil.copy2 makes, which keeps named streams
    _winapi: Any = importlib.import_module("_winapi")
    _copy_file_2: Any = _winapi.CopyFile2
    _COPY_FILE_FLAGS = _winapi.COPY_FILE_ALLOW_DECRYPTED_DESTINATION | getattr(
        _winapi, "COPY_FILE_FAIL_IF_EXISTS", 0x1  # never over a name the copy already holds
    )
except (ImportError, AttributeError):
    _copy_file_2, _COPY_FILE_FLAGS = None, 0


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


def _copy_new(source: str, target: str) -> str:
    """``shutil.copy2`` into a name nothing holds yet: a link already there, dangling or not
    (``a`` beside ``A`` on a case-blind volume), fails the copy instead of being written
    through. Where
    copy2 copies natively (``CopyFile2``), so does this, told to fail on an existing name;
    elsewhere the bytes go through the handle that makes the file, so a volume that makes
    new files read-only still receives them before ``copystat`` gives the file its mode."""
    if _copy_file_2 is not None:
        if os.path.lexists(target):  # any name the copy holds, a dangling link included
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), target)
        try:
            _copy_file_2(os.fsdecode(source), os.fsdecode(target), _COPY_FILE_FLAGS)
            return target
        except OSError as exc:  # copy2 falls back on access denied; here only if nothing was made
            if getattr(exc, "winerror", None) != _ERROR_ACCESS_DENIED or os.path.lexists(target):
                raise
    if stat.S_ISFIFO(os.stat(source).st_mode):  # what shutil.copyfile refuses
        raise shutil.SpecialFileError(f"`{source}` is a named pipe")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with open(source, "rb") as reader, open(os.open(target, flags, 0o666), "wb") as writer:
        _copy_bytes(reader, writer)
    shutil.copystat(source, target)
    return target


def _copy_bytes(reader: Any, writer: Any) -> None:
    """The file's bytes the way ``shutil.copyfile`` moves them where it can: the kernel's
    ``copy_file_range`` (a volume may share the extents instead of writing them), then
    ``sendfile`` on Linux, then a buffered copy. As in shutil, a call that fails before it
    copied anything gives way to the next, unless the volume is full (``ENOSPC``); an error
    after bytes were copied raises."""
    source_fd, target_fd = reader.fileno(), writer.fileno()
    for name in ("copy_file_range", "sendfile") if _SENDFILE_TO_A_FILE else ("copy_file_range",):
        call = getattr(os, name, None)
        copied = False
        try:
            while call is not None:
                if name == "copy_file_range":
                    sent = call(source_fd, target_fd, _FAST_COPY_CHUNK)
                else:
                    sent = call(target_fd, source_fd, None, _FAST_COPY_CHUNK)
                if not sent:
                    if copied:
                        return
                    break  # an empty file, or a call that copies nothing here: the next one says
                copied = True
        except OSError as exc:
            if copied or exc.errno == errno.ENOSPC:
                raise
    shutil.copyfileobj(reader, writer)


def _make_link(path: str, target: str) -> None:
    """Make the link at *target* with the type and metadata of the link at *path*, as copystat
    applies them; copytree gives the folder its own mode and flags after its entries."""
    info, linkto = os.lstat(path), os.readlink(path)
    _symlink(linkto, target, _is_directory_link(path))
    no_follow = os.supports_follow_symlinks
    if os.utime in no_follow:
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns), follow_symlinks=False)
    for name, value in _link_xattrs(path):
        with _ignoring(_XATTR_SKIP):
            os.setxattr(target, name, value, follow_symlinks=False)
    if os.chmod in no_follow:
        with contextlib.suppress(NotImplementedError):  # as copystat: no lchmod after all
            os.chmod(target, stat.S_IMODE(info.st_mode), follow_symlinks=False)
    if getattr(info, "st_flags", 0) and getattr(os, "chflags", None) in no_follow:
        with _ignoring(_FLAG_SKIP):
            os.chflags(target, info.st_flags, follow_symlinks=False)  # type: ignore[attr-defined,unused-ignore]


def left_out_line(relative: str, kind: str) -> str:
    """The sentence that names one entry :func:`copy_workspace_tree` left out, or for kind
    ``"more"`` counts (*relative* is the count) the entries past the named ones."""
    if kind == "more":
        return f"left {relative} more entries out of the copy (junctions or links not named)"
    why = "a directory junction" if kind == "junction" else "a link this account cannot create"
    return f"left {relative!r} out of the copy ({why})"


def copy_workspace_tree(src: Path, dst: Path, *, ignore: _Ignore | None) -> list[tuple[str, str]]:
    """``copytree(src, dst, symlinks=True, ignore=ignore)``, links apart; returns ``(path
    relative to src, "junction" | "link")`` per entry left out, the first
    ``_LEFT_OUT_NAMED`` of them, then ``(count, "more")`` for the rest. Other link, file and
    folder errors raise, named the same way. Each link is made when the walk reaches its folder, before
    copytree gives that folder its mode and flags, so nothing is held past the folder."""
    left_out: list[tuple[str, str]] = []
    more = [0, 0]
    errors: list[tuple[str, str, str]] = []

    def _leave_out(relative: str, kind: str) -> None:
        if len(left_out) < _LEFT_OUT_NAMED:
            left_out.append((Path(relative).as_posix(), kind))
        else:
            more[0] += 1

    def _error(path: str, target: str, why: str) -> None:
        if len(errors) < _LEFT_OUT_NAMED:
            errors.append((path, target, why))
        else:
            more[1] += 1

    def _copy(source: str, target: str) -> str:
        try:  # each file's failure is recorded here, so copytree's own list holds no file
            _copy_new(source, target)
        except OSError as exc:
            _error(source, target, str(exc))
        return target

    def _ignore(directory: str, names: list[str]) -> set[str]:
        skip = set(ignore(directory, names)) if ignore is not None else set()
        # copytree's own makedirs, exclusive as its own is: a folder already in the copy raises.
        folder = os.path.join(dst, os.path.relpath(directory, src))
        try:
            os.makedirs(folder)
        except OSError as exc:
            if directory == os.fspath(src):
                raise  # the copy root's own error, raised as copytree raises it
            _error(directory, folder, str(exc))
            raise shutil.Error([]) from None  # recorded; the parent copytree skips the folder
        for name in [n for n in names if n not in skip]:
            path = os.path.join(directory, name)
            if os.path.islink(path):
                skip.add(name)
                target = os.path.join(dst, relative := os.path.relpath(path, src))
                try:
                    _make_link(path, target)
                except OSError as exc:
                    if getattr(exc, "winerror", None) == _ERROR_PRIVILEGE_NOT_HELD:
                        _leave_out(relative, "link")
                    else:
                        _error(path, target, str(exc))
            elif platform_compat.is_link_or_junction(path):
                _leave_out(os.path.relpath(path, src), "junction")
                skip.add(name)
            elif os.path.isdir(path):
                try:  # copytree lists the folder next; one it cannot list is recorded here
                    os.scandir(path).close()
                except OSError as exc:
                    skip.add(name)
                    _error(path, os.path.join(folder, name), str(exc))
        return skip

    try:  # _ignore has made each folder by the time copytree's own makedirs runs
        shutil.copytree(
            src, dst, symlinks=True, ignore=_ignore, copy_function=_copy, dirs_exist_ok=True
        )
    except shutil.Error as exc:
        for path, target, why in exc.args[0]:  # a folder's own copystat error, under the same cap
            _error(path, target, why)
    if errors:
        raise shutil.Error(errors + ([("", "", f"and {more[1]} more errors")] if more[1] else []))
    return left_out + ([(str(more[0]), "more")] if more[0] else [])
