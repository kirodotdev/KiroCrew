from __future__ import annotations

import ctypes
import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_ARCHIVE = 0x20
FILE_ATTRIBUTE_NORMAL = 0x80
FILE_ATTRIBUTE_TEMPORARY = 0x100
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_NOT_CONTENT_INDEXED = 0x2000
_CARRIED = FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM
_SETTABLE = (
    FILE_ATTRIBUTE_READONLY
    | FILE_ATTRIBUTE_HIDDEN
    | FILE_ATTRIBUTE_SYSTEM
    | FILE_ATTRIBUTE_ARCHIVE
    | FILE_ATTRIBUTE_TEMPORARY
    | FILE_ATTRIBUTE_OFFLINE
    | FILE_ATTRIBUTE_NOT_CONTENT_INDEXED
)


def _read_attributes(path: str) -> tuple[os.stat_result, int]:
    info = os.lstat(path)
    return info, int(getattr(info, "st_file_attributes", 0))


def _set_attributes(path: str, attributes: int) -> None:
    kernel32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    set_file_attributes = kernel32.SetFileAttributesW
    set_file_attributes.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    set_file_attributes.restype = ctypes.c_int
    if not set_file_attributes(path, attributes):
        raise getattr(ctypes, "WinError")(getattr(ctypes, "get_last_error")())


def _warn(message: str, exc: OSError) -> None:
    logger.warning(
        "%s (%s, winerror %s)", message, type(exc).__name__, getattr(exc, "winerror", None)
    )


def carry_hidden_system(src: Path | str, dst: Path | str) -> int | None:
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        info, attributes = _read_attributes(str(dst))
    except FileNotFoundError:
        return None
    except OSError as exc:
        _warn("could not read a file's attributes before replacing it", exc)
        return None
    carried = attributes & _CARRIED
    if (
        not carried
        or not stat.S_ISREG(info.st_mode)
        or platform_compat.lstat_is_name_surrogate(info)
    ):
        return None
    try:
        _, staged = _read_attributes(str(src))
        _set_attributes(str(src), (staged & _SETTABLE) | carried)
    except OSError as exc:
        _warn("could not keep the Hidden or System attribute on a replaced file", exc)
        return None
    return staged & _SETTABLE or FILE_ATTRIBUTE_NORMAL


def _read_only_file_id(path: Path | str) -> tuple[int, int] | None:
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_mode & stat.S_IWRITE
        or platform_compat.lstat_is_name_surrogate(info)
        or not info.st_ino
    ):
        return None
    return info.st_dev, info.st_ino


def _restore_read_only(path: Path | str, file_id: tuple[int, int]) -> None:
    try:
        info = os.lstat(path)
        if (info.st_dev, info.st_ino) == file_id and info.st_mode & stat.S_IWRITE:
            os.chmod(path, stat.S_IMODE(info.st_mode) & ~stat.S_IWRITE)
    except FileNotFoundError:
        pass
    except OSError as exc:
        _warn("could not put back a file's read-only attribute after a failed replace", exc)


@contextmanager
def replace_attributes_kept(src: Path | str, dst: Path | str) -> Iterator[None]:
    read_only_id = _read_only_file_id(dst)
    staged = carry_hidden_system(src, dst)
    try:
        yield
    except BaseException:
        try:
            if staged is not None:
                try:
                    _set_attributes(str(src), staged)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    _warn("could not put back a temp file's attributes after a failed replace", exc)
        finally:
            if read_only_id is not None:
                _restore_read_only(dst, read_only_id)
        raise
