"""Whether a Windows window's program file is one an ``allowed_apps`` entry may cover.

An allowed-apps entry names a program, and on Windows it covers a window only when
three things hold for the program file the kernel reports for the window's process:

1. **the reported path still names itself.** The kernel fixed that string when the
   process was created, and a path resolved later follows whatever links exist now. So
   the reported path, with only case, 8.3 short names and the ``\\\\?\\`` prefix allowed to
   differ, must equal its own strict resolution. A path with a junction, a symlink or a
   ``subst`` drive on it is refused, and so is anything that is not a plain drive-letter
   path (UNC, a mapped network drive, a device path) or that names a stream;
2. **the file sits under a protected install root and this account cannot change it,
   nor any folder from the file's own up to that root.** That is the launch path's own
   question, asked of the same owner (:func:`launch_windows.installed_program_verdict`),
   with one identity-only addition: a file directly in the Windows folder, where File
   Explorer lives. A hosted window is judged on its host's program file the same way;
3. **the gateway can judge it at all.** An elevated gateway can change every install
   folder, so nothing can be vouched for, and a 32-bit gateway on 64-bit Windows sees
   different system folders from the app. Both are refused before any file is examined.

:func:`read_image_path` runs once per distinct path after the window enumeration
returns, never inside its callback. :func:`anchor_refusal` and :func:`gateway_refusal`
are what ``WindowsBackend.verify_anchor`` answers with. Every refusal names a remedy, and
none reuses the launch path's text, because the operator's next step differs.

Native calls are deferred into the functions that make them, with declared argument
types, so this module imports on any platform and every reader answers ``None`` rather
than raising.
"""

from __future__ import annotations

import logging
import ntpath
import os
import threading
from dataclasses import dataclass
from typing import Callable

from kiro_crew import platform_compat
from kiro_crew.computer_use import launch_windows
from kiro_crew.computer_use.app_identity import (
    ANCHOR_HOST_TITLE,
    ANCHOR_IMAGE_PATH,
    EMPTY_LIST_REMEDY,
    REASON_UNCHECKED,
)
from kiro_crew.computer_use.types import (
    ANCHOR_LAUNCH_TARGET,
    AppRef,
)

logger = logging.getLogger(__name__)

#: The window host processes, by file name, lowercase. One of these fronts many packaged
#: apps, and a window it fronts is named by its title (``apps_windows``). A file of this
#: name is a host only at the system folder path, and only when this account cannot
#: change it (:func:`is_system_window_host`).
WINDOW_HOST_PROCESSES: frozenset[str] = frozenset(
    {
        "applicationframehost.exe",  # packaged / UWP apps
        "runtimebroker.exe",
    }
)

#: :attr:`ImageReading.issue` values. Empty means the reading is anchored.
ISSUE_UNREPORTED = "unreported"
ISSUE_UNSUPPORTED_FORM = "unsupported_form"
ISSUE_UNRESOLVED = "unresolved"
ISSUE_ELSEWHERE = "elsewhere"

_WIN32_PREFIX = "\\\\?\\"
_WIN32_UNC_PREFIX = "\\\\?\\UNC\\"

REASON_NOT_INSTALLED_FOR_ALL = (
    "it matches an allowed-apps entry by name, but its program file {path} is not installed "
    "for all users, so the entry does not cover it. On Windows an allowed-apps entry matches "
    "a program under Program Files, System32, directly in the Windows folder or in the Store "
    "package folder. Install the app for all users, or " + EMPTY_LIST_REMEDY
)
REASON_CHANGEABLE = (
    "it matches an allowed-apps entry by name, but its program file {path} can be changed by "
    "this Windows account ({changeable}), so the entry does not cover it. Reinstall the app "
    "for all users or fix the folder's permissions, or " + EMPTY_LIST_REMEDY
)
REASON_UNREPORTED = (
    "it matches an allowed-apps entry by name, but Windows did not report its program file, "
    "so the entry does not cover it. To work with this app, " + EMPTY_LIST_REMEDY
)
REASON_UNRESOLVED = (
    "it matches an allowed-apps entry by name, but its program file {path} could not be "
    "opened to check it, so the entry does not cover it. If the app was moved or updated "
    "since it started, restart it; otherwise " + EMPTY_LIST_REMEDY
)
REASON_RESOLVES_ELSEWHERE = (
    "it matches an allowed-apps entry by name, but the program file path Windows reported "
    "for it, {path}, now leads through a link to another location, so the entry does not "
    "cover it. Start the app from its install folder rather than through a link, or "
    + EMPTY_LIST_REMEDY
)
REASON_ELEVATED = (
    "it matches an allowed-apps entry by name, but this gateway runs with administrator "
    "rights, which can change every install folder, so no program file can be checked "
    "against the entry. Run the gateway as a standard user, or " + EMPTY_LIST_REMEDY
)
REASON_WOW64 = (
    "it matches an allowed-apps entry by name, but this gateway runs as a 32-bit process on "
    "64-bit Windows, which sees different system folders from the app, so the entry cannot "
    "be checked. Run the gateway on a 64-bit Python, or " + EMPTY_LIST_REMEDY
)
#: The two refusals for a hosted window. The file judged is the system program that shows
#: the window, not the app's own, so neither names a reinstall of the app as the remedy.
REASON_HOST_CHANGEABLE = (
    "it matches an allowed-apps entry by name, but its window is shown by the system "
    "program {path}, which this Windows account can change ({changeable}), so the entry "
    "does not cover it. Restore the default Windows permissions of {changeable}, or "
    + EMPTY_LIST_REMEDY
)
REASON_HOST_UNCHECKED = (
    "it matches an allowed-apps entry by name, but the system program that shows its window "
    "could not be checked, so the entry does not cover it. To work with this app, "
    + EMPTY_LIST_REMEDY
)

#: ``GetDriveTypeW`` answers for a drive this check may read a file on without the
#: network: ``DRIVE_REMOVABLE``, ``DRIVE_FIXED``, ``DRIVE_CDROM`` and ``DRIVE_RAMDISK``.
#: ``DRIVE_REMOTE`` (4), ``DRIVE_UNKNOWN`` (0) and ``DRIVE_NO_ROOT_DIR`` (1) are refused.
_LOCAL_DRIVE_TYPES = frozenset({2, 3, 5, 6})

#: ``TokenElevation`` in the ``TOKEN_INFORMATION_CLASS`` enum, and ``TOKEN_QUERY``.
_TOKEN_ELEVATION_CLASS = 20
_TOKEN_QUERY = 0x0008


@dataclass(frozen=True)
class ImageReading:
    """What a reported program path resolves to.

    ``canonical`` is the strict resolution, in the file system's own case, when
    ``issue`` is empty. Otherwise ``issue`` says why the path anchors nothing and
    ``path`` is the reported string, for the refusal to name.
    """

    path: str
    canonical: str = ""
    issue: str = ""


def _strip_win32_prefix(path: str) -> str:
    """*path* without a leading ``\\\\?\\`` (``\\\\?\\UNC\\`` becomes ``\\\\``)."""
    if path.startswith(_WIN32_UNC_PREFIX):
        return "\\\\" + path[len(_WIN32_UNC_PREFIX) :]
    if path.startswith(_WIN32_PREFIX):
        return path[len(_WIN32_PREFIX) :]
    return path


def _is_drive_letter_path(path: str) -> bool:
    """Whether *path* is ``X:\\...`` with no stream name in its last component."""
    if len(path) < 3 or not path[0].isalpha() or path[1] != ":" or path[2] != "\\":
        return False
    return ":" not in ntpath.basename(path)


def _drive_type(path: str) -> "int | None":
    """``GetDriveTypeW`` of *path*'s drive root, or ``None`` when it cannot be read.

    Asked before any read of the path itself, so a program on a network share (a mapped
    drive letter included) is refused without waiting on the network.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetDriveTypeW.restype = wintypes.UINT
        return int(kernel32.GetDriveTypeW(path[:3]))
    except Exception:  # noqa: BLE001 - an unknown drive anchors nothing
        logger.debug("computer-use: GetDriveTypeW failed for %s", path, exc_info=True)
        return None


def _long_path(path: str) -> "str | None":
    """``GetLongPathNameW`` of *path*: 8.3 short names expanded, nothing else. ``None`` on failure."""
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.GetLongPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        kernel32.GetLongPathNameW.restype = wintypes.DWORD
        needed = kernel32.GetLongPathNameW(path, None, 0)
        if not needed:
            return None
        buf = ctypes.create_unicode_buffer(needed)
        written = kernel32.GetLongPathNameW(path, buf, needed)
        if not 0 < written < needed:
            return None
        return str(buf.value)
    except Exception:  # noqa: BLE001 - an unreadable path anchors nothing
        logger.debug("computer-use: GetLongPathNameW failed for %s", path, exc_info=True)
        return None


def _final_path(path: str) -> "str | None":
    """*path* strictly resolved (``GetFinalPathNameByHandleW``), or ``None`` on failure."""
    try:
        return os.path.realpath(path, strict=True)
    except (OSError, ValueError):
        return None


def read_image_path(reported: str) -> ImageReading:
    """Resolve a program path the kernel *reported*, accepting it only if it names itself.

    Never raises. A path on a drive that is not local is refused before it is read. The
    two forms compared are the LONG form (8.3 names expanded) and the RESOLVED form (every
    link followed); equal with only ASCII case folded (``launch_windows.fold_path``) means
    no link sits on the path now, so the directories the protection walk tests are the
    ones the process was created through.
    """
    path = _strip_win32_prefix((reported or "").strip())
    if not path:
        return ImageReading(path="", issue=ISSUE_UNREPORTED)
    if not _is_drive_letter_path(path) or _drive_type(path) not in _LOCAL_DRIVE_TYPES:
        return ImageReading(path=path, issue=ISSUE_UNSUPPORTED_FORM)
    long_form = _long_path(path)
    resolved = _final_path(path)
    if long_form is None or resolved is None:
        return ImageReading(path=path, issue=ISSUE_UNRESOLVED)
    long_form = _strip_win32_prefix(long_form)
    resolved = _strip_win32_prefix(resolved)
    if not _is_drive_letter_path(resolved):
        return ImageReading(path=path, issue=ISSUE_UNSUPPORTED_FORM)
    if launch_windows.fold_path(long_form) != launch_windows.fold_path(resolved):
        return ImageReading(path=path, issue=ISSUE_ELSEWHERE)
    return ImageReading(path=path, canonical=resolved)


def _system_folder() -> str:
    """The system folder a window host must sit in, or ``""``.

    The first entry of ``platform_compat._windows_system_dirs()``, which is the
    ``GetSystemDirectoryW`` answer whenever that call succeeds.
    """
    dirs = platform_compat._windows_system_dirs()
    return dirs[0] if dirs else ""


def is_system_window_host(canonical: str) -> bool:
    """Whether *canonical* is a window host at its system folder path.

    Three conditions: its file name is a :data:`WINDOW_HOST_PROCESSES` entry, the whole
    path equals ``<system folder>\\<file name>`` (the first ``GetSystemDirectoryW``-derived
    entry of ``platform_compat._windows_system_dirs()``), and this account cannot change
    the file (``launch_windows._file_is_replaceable``). The last check reads the file's
    owner and security descriptor (or, where this account may not read that descriptor,
    opens the file once per right) and never writes, so the listing creates nothing and
    walks no folder. This decides how a window is NAMED, never whether an allowed-apps
    entry covers it: when one matches a hosted window, :func:`anchor_refusal` asks the
    installed-program verdict of the host's file, which also judges the system folder that
    holds it, and an elevated gateway is refused by :func:`gateway_refusal` before that.
    Never raises.
    """
    try:
        name = ntpath.basename(canonical)
        if launch_windows.fold_path(name) not in WINDOW_HOST_PROCESSES:
            return False
        system = _system_folder()
        if not system:
            return False
        expected = ntpath.join(system, name)
        if launch_windows.fold_path(canonical) != launch_windows.fold_path(expected):
            return False
        return not launch_windows._file_is_replaceable(canonical)
    except Exception:  # noqa: BLE001 - an unchecked host is an ordinary app
        logger.debug("computer-use: the window host check failed", exc_info=True)
        return False


_facts_lock = threading.Lock()
#: Successful reads only, per process: neither answer can change for a running
#: process's own primary token, and a failed read is retried on the next call.
_facts: dict[str, bool] = {}


def _cached_fact(name: str, read: "Callable[[], bool | None]") -> "bool | None":
    with _facts_lock:
        if name in _facts:
            return _facts[name]
    value = read()
    if value is None:
        return None
    with _facts_lock:
        _facts[name] = bool(value)
    return bool(value)


def _read_is_wow64() -> "bool | None":
    """``IsWow64Process`` for this process, or ``None`` when it cannot be read."""
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.IsWow64Process.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        kernel32.IsWow64Process.restype = wintypes.BOOL
        flag = wintypes.BOOL()
        if not kernel32.IsWow64Process(kernel32.GetCurrentProcess(), ctypes.byref(flag)):
            return None
        return bool(flag.value)
    except Exception:  # noqa: BLE001 - an unknown answer refuses
        logger.debug("computer-use: IsWow64Process failed", exc_info=True)
        return None


def _read_is_elevated() -> "bool | None":
    """``TokenElevation`` of this process's token, or ``None`` when it cannot be read."""
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
        ):
            return None
        try:
            # TOKEN_ELEVATION is a single DWORD, TokenIsElevated.
            elevation = wintypes.DWORD()
            size = wintypes.DWORD()
            if not advapi32.GetTokenInformation(
                token,
                _TOKEN_ELEVATION_CLASS,
                ctypes.byref(elevation),
                ctypes.sizeof(elevation),
                ctypes.byref(size),
            ):
                return None
            return bool(elevation.value)
        finally:
            kernel32.CloseHandle(token)
    except Exception:  # noqa: BLE001 - an unknown answer refuses
        logger.debug("computer-use: reading the token elevation failed", exc_info=True)
        return None


def is_wow64_gateway() -> "bool | None":
    """Whether this gateway is a 32-bit process on 64-bit Windows; ``None`` if unknown."""
    return _cached_fact("wow64", _read_is_wow64)


def is_elevated_gateway() -> "bool | None":
    """Whether this gateway's token is elevated; ``None`` if unknown."""
    return _cached_fact("elevated", _read_is_elevated)


def reset_gateway_facts() -> None:
    """Forget the cached gateway facts. For tests."""
    with _facts_lock:
        _facts.clear()


def gateway_refusal() -> "str | None":
    """Why this gateway cannot check any program file, or ``None`` when it can.

    Read before any file is examined, so an elevated gateway writes no probe file and a
    32-bit one is told the real reason rather than a misleading "not installed".
    """
    wow64 = is_wow64_gateway()
    if wow64 is None:
        return REASON_UNCHECKED
    if wow64:
        return REASON_WOW64
    elevated = is_elevated_gateway()
    if elevated is None:
        return REASON_UNCHECKED
    if elevated:
        return REASON_ELEVATED
    return None


def image_anchor_refusal(image_path: str, *, hosted: bool = False) -> "str | None":
    """Why the program file at *image_path* is not one an entry may cover, or ``None``.

    *hosted* says the file is the system program that shows the matched window rather
    than the app's own program file. It is judged the same way, and only the refusal's
    wording differs (:data:`REASON_HOST_CHANGEABLE`, :data:`REASON_HOST_UNCHECKED`).
    """
    reading = read_image_path(image_path)
    if hosted:
        return _host_refusal(reading)
    if reading.issue == ISSUE_UNREPORTED:
        return REASON_UNREPORTED
    if reading.issue == ISSUE_UNRESOLVED:
        return REASON_UNRESOLVED.format(path=reading.path)
    if reading.issue == ISSUE_UNSUPPORTED_FORM:
        return REASON_NOT_INSTALLED_FOR_ALL.format(path=reading.path)
    if reading.issue == ISSUE_ELSEWHERE:
        return REASON_RESOLVES_ELSEWHERE.format(path=reading.path)
    verdict = launch_windows.installed_program_verdict(reading.canonical, identity=True)
    if verdict is None:
        return None
    if verdict.kind == launch_windows.VERDICT_CHANGEABLE:
        return REASON_CHANGEABLE.format(path=reading.canonical, changeable=verdict.changeable_path)
    return REASON_NOT_INSTALLED_FOR_ALL.format(path=reading.canonical)


def _host_refusal(reading: ImageReading) -> "str | None":
    """:func:`image_anchor_refusal` for a window host's file: the same checks, its own text."""
    if reading.issue:
        return REASON_HOST_UNCHECKED
    verdict = launch_windows.installed_program_verdict(reading.canonical, identity=True)
    if verdict is None:
        return None
    if verdict.kind == launch_windows.VERDICT_CHANGEABLE:
        return REASON_HOST_CHANGEABLE.format(
            path=reading.canonical, changeable=verdict.changeable_path
        )
    return REASON_HOST_UNCHECKED


def anchor_refusal(app: AppRef) -> "str | None":
    """The built-in Windows driver's answer for *app*, after :func:`gateway_refusal`.

    * an image-path ref is judged on its program file (:func:`image_anchor_refusal`);
    * a hosted ref is judged on its host's program file the same way, with refusals that
      name the host. The listing classified the host from its file alone
      (:func:`is_system_window_host`); the verdict adds every folder from the file up to
      the system folder, so a host this account could change through a folder covers
      nothing;
    * a launch target needs nothing more: ``launch_windows.resolve_target`` refuses an
      unprotected file before the spawn, and the launched window is checked on its own
      program file afterwards;
    * anything else, including a ref built without the reader, is refused.
    """
    if app.anchor == ANCHOR_IMAGE_PATH:
        return image_anchor_refusal(app.image_path)
    if app.anchor == ANCHOR_HOST_TITLE:
        return image_anchor_refusal(app.image_path, hosted=True)
    if app.anchor == ANCHOR_LAUNCH_TARGET:
        return None
    return REASON_UNCHECKED


__all__ = [
    "ISSUE_ELSEWHERE",
    "ISSUE_UNREPORTED",
    "ISSUE_UNRESOLVED",
    "ISSUE_UNSUPPORTED_FORM",
    "REASON_CHANGEABLE",
    "REASON_ELEVATED",
    "REASON_HOST_CHANGEABLE",
    "REASON_HOST_UNCHECKED",
    "REASON_NOT_INSTALLED_FOR_ALL",
    "REASON_RESOLVES_ELSEWHERE",
    "REASON_UNREPORTED",
    "REASON_UNRESOLVED",
    "REASON_WOW64",
    "WINDOW_HOST_PROCESSES",
    "ImageReading",
    "anchor_refusal",
    "gateway_refusal",
    "image_anchor_refusal",
    "is_elevated_gateway",
    "is_system_window_host",
    "is_wow64_gateway",
    "read_image_path",
    "reset_gateway_facts",
]
