"""Give an idle embedding model's weight pages back without unloading it.

The mapped GGUF weights are the largest part of a loaded model's memory (about
600 MiB resident for the shipped model). After a short idle period the embedder
asks the kernel to drop this process's copy of those pages (Linux). The model,
its context and the file mapping stay. A person showing up, or the next embed,
maps the pages back from the page cache in one pass on a side thread, so the
next embed reads them at its usual speed. The vectors are unchanged. The full
unload after ``memory.embedding_idle_evict_secs`` still follows. On Windows a
fresh load reads its mapped pages in before the model is published.

Dropping the pages is safe at any time and from any thread: only read-only
mappings of the model file are advised, and their pages are clean copies of the
file, which the kernel may already drop and re-read under memory pressure.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from ctypes import wintypes
from typing import TYPE_CHECKING

from kiro_crew.platform_compat_links import _win_final_path

if TYPE_CHECKING:
    from kiro_crew.embeddings_llama import LlamaCppEmbedder

logger = logging.getLogger("kiro_crew.embeddings")

_MADV_WILLNEED = 3
_MADV_DONTNEED = 4
_MADV_POPULATE_READ = 22  # Linux 5.14+; an older kernel answers EINVAL
_MEM_COMMIT = 0x1000
_MEM_MAPPED = 0x40000
_FILE_NAME_OPENED_NT = 0x8 | 0x2  # FILE_NAME_OPENED | VOLUME_NAME_NT, GetMappedFileNameW's spelling
_READ_CHUNK_BYTES = 1 << 20


class _MemoryBasicInformation(ctypes.Structure):
    """kernel32 ``MEMORY_BASIC_INFORMATION`` (64-bit layout)."""

    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", ctypes.c_ulong),
        ("PartitionId", ctypes.c_ushort),
        ("RegionSize", ctypes.c_size_t),
        ("State", ctypes.c_ulong),
        ("Protect", ctypes.c_ulong),
        ("Type", ctypes.c_ulong),
    ]


def _madvise() -> "object | None":
    """libc's ``madvise`` on Linux, else None."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        fn = ctypes.CDLL(None, use_errno=True).madvise
    except (OSError, AttributeError):
        return None
    fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    fn.restype = ctypes.c_int
    return fn


def read_only_mappings(path: "str | os.PathLike[str]") -> "list[tuple[int, int]]":
    """Address ranges of this process's read-only mappings of *path* (Linux)."""
    if not sys.platform.startswith("linux"):
        return []
    target = os.path.realpath(path)
    ranges: list[tuple[int, int]] = []
    try:
        with open("/proc/self/maps", encoding="utf-8", errors="replace") as maps:
            for line in maps:
                parts = line.rstrip("\n").split(maxsplit=5)
                if len(parts) < 6 or "w" in parts[1] or parts[5] != target:
                    continue
                lo, hi = (int(x, 16) for x in parts[0].split("-"))
                ranges.append((lo, hi))
    except (OSError, ValueError):
        return []
    return ranges


def _windows_views(path: str) -> "list[tuple[int, int]]":  # pragma: no cover - Windows
    """Address ranges of this process's committed views of *path* (Windows); [] if unread."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return []
    try:
        target = _win_final_path(fd, _FILE_NAME_OPENED_NT)
    finally:
        os.close(fd)
    if not target:
        return []
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    query = kernel32.VirtualQuery
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MemoryBasicInformation), ctypes.c_size_t]
    query.restype = ctypes.c_size_t
    mapped_name = kernel32.K32GetMappedFileNameW
    mapped_name.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD]
    mapped_name.restype = wintypes.DWORD
    process = kernel32.GetCurrentProcess()
    name = ctypes.create_unicode_buffer(32768)
    info = _MemoryBasicInformation()
    ranges: list[tuple[int, int]] = []
    address = 0
    while query(address, ctypes.byref(info), ctypes.sizeof(info)):
        base = info.BaseAddress or 0
        if (
            info.Type == _MEM_MAPPED
            and info.State == _MEM_COMMIT
            and mapped_name(process, base, name, len(name))
            and name.value.casefold() == target.casefold()
        ):
            ranges.append((base, base + info.RegionSize))
        address = base + info.RegionSize
    return ranges


def populate_weight_pages(path: "str | os.PathLike[str]") -> None:
    """Read a just-loaded model's mapped weight pages into this process on Windows, as llama.cpp's
    ``MAP_POPULATE`` load does on Linux (memory spec: "A load reads its weight pages in")."""
    if sys.platform == "win32":
        _read_windows_views_in(os.fspath(path))


def _read_windows_views_in(path: str) -> None:  # pragma: no cover - Windows
    chunk = ctypes.create_string_buffer(_READ_CHUNK_BYTES)
    for lo, hi in _windows_views(path):
        try:
            # memmove releases the GIL while the pages fault in; string_at would hold it.
            for address in range(lo, hi, _READ_CHUNK_BYTES):
                ctypes.memmove(chunk, address, min(_READ_CHUNK_BYTES, hi - address))
        except OSError:
            logger.debug("Could not read a view of the embedding model in", exc_info=True)


def _advise(ranges: "list[tuple[int, int]]", advice: int) -> bool:
    madvise = _madvise()
    if madvise is None:
        return False
    ok = True
    for lo, hi in ranges:
        if madvise(lo, hi - lo, advice) != 0:  # type: ignore[operator]
            ok = False
    return ok


def drop_weight_pages(path: "str | os.PathLike[str]") -> bool:
    """Drop this process's resident pages of *path*'s read-only mappings.

    False when the process maps no such page range (another platform, a model
    that is not a mapped file), so there is nothing to give back.
    """
    ranges = read_only_mappings(path)
    if not ranges:
        return False
    if not _advise(ranges, _MADV_DONTNEED):
        logger.debug("Could not drop the embedding model's weight pages")
    return True


def map_weight_pages(path: "str | os.PathLike[str]") -> bool:
    """Map *path*'s pages back; True only when every range was eagerly populated.

    False means there were no mappings or only best-effort readahead was requested.
    """
    ranges = read_only_mappings(path)
    if not ranges:
        return False
    if _advise(ranges, _MADV_POPULATE_READ):
        return True
    _advise(ranges, _MADV_WILLNEED)
    return False


def rest_if_idle(emb: "LlamaCppEmbedder", idle_secs: float) -> bool:
    """Give back *emb*'s weight pages when nothing used it for ``idle_secs``.

    Returns True if it did. The model stays loaded; :func:`wake_embedder` maps the
    pages back. Refused while work is queued, running or pacing, like
    ``evict_if_idle``, and done holding the inference lock so no embed is inside
    the model while its pages go. A child-process model is asked to do it itself.
    """
    llm = emb._llm
    if llm is None or emb._closed or emb._rested or emb._rest_unsupported:
        return False
    if time.monotonic() - emb._last_used < idle_secs or emb._jobs.qsize():
        return False
    if emb._inflight or time.monotonic() < emb._bulk_ready_at:
        return False
    # Imported here: only a process that rests an in-process model needs the buffer
    # reader (and its ``mmap``), and most that load this module never do.
    from kiro_crew.embeddings_rest_buffers import drop_context_buffers, locate_kv

    child_rest = getattr(llm, "rest", None)  # ChildLlama
    if not callable(child_rest):
        locate_kv(llm)  # once per model, outside the lock: it reads memory for a while
    if not emb._lock.acquire(blocking=False):
        return False  # inference running right now
    freed = 0
    try:
        if llm is not emb._llm or emb._jobs.qsize() or emb._inflight:
            return False
        if callable(child_rest):
            # A child whose model maps no file pages has nothing to give back either.
            emb._rest_unsupported = not getattr(llm, "maps_pages", False)
            # child_rest() is False while the child restarts: asked again later.
            rested = not emb._rest_unsupported and bool(child_rest())
        else:
            rested = drop_weight_pages(emb.model_path)
            # A model that maps no file pages here has nothing to give back.
            emb._rest_unsupported = not rested
            if rested:
                freed = drop_context_buffers(llm)
        if not rested:
            return False
        emb._rested = True
    finally:
        emb._lock.release()
    # The child drops its buffers itself and does not report a size.
    buffers = "" if callable(child_rest) else f" and {freed / (1 << 20):.0f} MiB of its buffers"
    logger.info(
        "Embedding model idle for %.0f s: gave back its weight pages%s; "
        "the next embed maps them in again",
        idle_secs,
        buffers,
    )
    return True


def wake_embedder(emb: "LlamaCppEmbedder") -> None:
    """Map a rested model's weight pages back in on a side thread; never waits."""
    if not emb._rested:
        return
    llm = emb._llm
    emb._rested = False
    if llm is None or emb._closed:
        return
    try:
        child_wake = getattr(llm, "wake", None)  # ChildLlama
        if callable(child_wake):
            child_wake()
        else:
            map_weight_pages_soon(emb.model_path)
    except Exception:  # noqa: BLE001 - the next embed maps the pages itself
        logger.debug("Waking the embedding model failed", exc_info=True)


def map_weight_pages_soon(path: "str | os.PathLike[str]") -> None:
    """:func:`map_weight_pages` on a daemon thread; returns at once.

    Safe beside a running decode: both only read the same clean file pages in.
    """
    threading.Thread(
        target=map_weight_pages, args=(os.fspath(path),), name="kc-wake-embed-pages", daemon=True
    ).start()
