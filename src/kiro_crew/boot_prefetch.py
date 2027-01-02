"""Have the files a gateway start opens one after another read at once, on Windows.

The first start after an install, an update or a reboot finds none of its files in
memory. It then waits for each compiled extension, for the DLLs behind it and for each
source it reads whole, one at a time, and the first open of a new file also waits for the
antivirus scan of it: 3 s of a 10 s start for 34 extensions, and up to 0.3 s for one
source file (Windows Server 2022, Defender on). :func:`start` reads the same files on a
few threads from the first line of the process, so the start's own open finds the file in
memory and its scan done. A start that finds them in memory spends a few hundredths of a
second of another core on it.

**What is read is thrown away.** Every module, DLL and source is still loaded and checked
where it always was, by the code that needs it. The list only says what to read early, so
a wrong, old or missing list costs time and nothing else.

**The list** is ``gateway-boot.<cache tag>.reads`` beside the boot image
(:mod:`kiro_crew.boot_image`), one path a line, relative to the folder the package is in.
Whoever makes the image makes the list (:func:`write_list`): a desktop build from its
traced start, a venv install after a start that made a new image.

This runs from ``kiro_crew/__init__``: standard library only, and only
what the interpreter has already loaded.
"""

from __future__ import annotations

import _thread
import os
import sys

TYPE_CHECKING = False  # ``typing`` itself is a dozen files this start would wait for
if TYPE_CHECKING:
    from typing import Iterable, Iterator

#: Threads that read. Most of the time is the disk's and the scanner's, so more than the
#: cores of a small laptop still helps.
_THREADS = 6
_CHUNK = 1 << 20
#: More lines than this is no list a start made.
_MAX_FILES = 2_000

_PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: Whether this process reads ahead. ``boot_image`` then leaves its own file to it.
started = False


def list_path() -> str:
    """Where this interpreter's list is read from."""
    return os.path.join(
        _PACKAGE_PARENT,
        "kiro_crew",
        "__pycache__",
        f"gateway-boot.{sys.implementation.cache_tag}.reads",
    )


def _listed() -> list[str]:
    """The files of the list. Only a relative line inside this install's own folders counts:
    a rooted one or one with a drive could name another machine, and opening that would
    sign in there."""
    try:
        with open(list_path(), encoding="utf-8") as stream:
            lines = stream.read().splitlines()
    except (OSError, ValueError):
        return []
    roots = _own_folders()
    out = []
    for line in lines[:_MAX_FILES]:
        if not line or line.startswith(("/", "\\")) or ":" in line:
            continue
        path = os.path.normpath(os.path.join(_PACKAGE_PARENT, line))
        if os.path.normcase(path).startswith(roots):
            out.append(path)
    return out


def _own_folders() -> tuple[str, ...]:
    """The folders of this interpreter and package, each ending in a separator."""
    return tuple(
        os.path.normcase(os.path.join(os.path.abspath(root), ""))
        for root in dict.fromkeys((sys.prefix, sys.base_prefix, _PACKAGE_PARENT))
    )


def _read(paths: Iterator[str]) -> None:
    """Read files until *paths*, shared with the other threads, has no more."""
    chunk = bytearray(_CHUNK)
    for path in paths:
        try:
            with open(path, "rb", buffering=0) as stream:
                while stream.readinto(chunk):
                    pass
        except (OSError, ValueError):
            pass


def start() -> None:
    """Read this install's list on a few threads. Returns at once, and never raises."""
    global started
    if sys.platform != "win32" or started or os.environ.get("KIROCREW_BOOT_IMAGE") == "0":
        return
    files = _listed()
    if not files:
        return
    started = True
    paths = iter(files)
    try:
        for _ in range(_THREADS):
            _thread.start_new_thread(_read, (paths,))
    except RuntimeError:  # no more threads: whichever started read the list
        pass


def read_all() -> None:
    """Read this install's list and return once it is read. The Windows installer runs
    this in an update it has unpacked beside the running app, so that the antivirus is
    done with the files before the first start (``website/electron/build/installer-switch.nsh``).
    An archive of modules is opened alone: that is when it is scanned, and a start reads
    little of it."""
    from kiro_crew import packed_modules

    _read(iter(_listed()))
    for archive in packed_modules.archive_paths(_PACKAGE_PARENT):
        try:
            with open(archive, "rb", buffering=0) as stream:
                stream.read(1)
        except OSError:
            pass


def _process_libraries() -> list[str]:
    """Every executable file this process has mapped, in the order Windows loaded them."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    process = wintypes.HANDLE(-1)  # this process
    enumerate_modules = kernel32.K32EnumProcessModules
    enumerate_modules.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HMODULE),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    file_name = kernel32.GetModuleFileNameW
    file_name.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    file_name.restype = wintypes.DWORD
    modules = (wintypes.HMODULE * 4096)()
    needed = wintypes.DWORD()
    if not enumerate_modules(process, modules, ctypes.sizeof(modules), ctypes.byref(needed)):
        return []
    buffer = ctypes.create_unicode_buffer(32768)
    out = []
    for module in modules[: min(len(modules), needed.value // ctypes.sizeof(wintypes.HMODULE))]:
        if file_name(module, buffer, len(buffer)):
            out.append(buffer.value)
    return out


def start_reads(image: str, first: Iterable[str], opened: Iterable[str]) -> list[str]:
    """What the next start of this install reads, each file once: the bytecode of the
    modules in *first* (imported before the image could serve them), *image*, the
    libraries this process loaded, and the *opened* files. Call it once the start is
    over."""
    bytecode = []
    for name in first:
        spec = getattr(sys.modules.get(name), "__spec__", None)
        cached = getattr(spec, "cached", None)
        if isinstance(cached, str) and os.path.isfile(cached):
            bytecode.append(cached)
    libraries = _process_libraries() if sys.platform == "win32" else []
    return list(dict.fromkeys((*bytecode, image, *libraries, *opened)))


def write_list(paths: Iterable[str], target: str | None = None) -> int:
    """Write the list of *paths* and return its length. A path that is no file is left
    out (a start probes for files that are not there), and so is one outside this
    interpreter's own folders: a system DLL is in memory already, and no other is the
    install's. Raises ``OSError``."""
    from kiro_crew.atomic_write import atomic_write

    roots = _own_folders()
    lines = []
    for path in paths:
        full = os.path.abspath(path)
        if not os.path.normcase(full).startswith(roots) or not os.path.isfile(full):
            continue
        try:
            lines.append(os.path.relpath(full, _PACKAGE_PARENT).replace(os.sep, "/"))
        except ValueError:  # another Windows drive
            continue
    lines = lines[:_MAX_FILES]
    atomic_write(target or list_path(), "".join(f"{line}\n" for line in lines))
    return len(lines)
