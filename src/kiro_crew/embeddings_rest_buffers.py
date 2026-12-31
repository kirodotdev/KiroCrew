"""Give a rested embedding model's key cache and output buffer pages back (Linux, glibc).

:mod:`kiro_crew.embeddings_rest` drops the weight pages of an idle model. The
context stays loaded, and so do two large scratch buffers that llama.cpp
allocates for it: the KV cache (224 MiB for the shipped model at 2,048 tokens,
fully resident because llama.cpp zero-fills it once) and the output buffer
(75 MiB). No embed reads what an earlier embed left in either of them:

- every decode clears the KV cells' metadata first, so attention never reads a
  cell the current decode did not write (``_install_metadata_kv_clear``); the
  query-prefix cache restores its cells from a saved copy after a clear
  (:mod:`kiro_crew.embeddings_prefix`), and the clear below makes it do so;
- the output rows are written by the decode that returns them.

So the pages can go back to the kernel. ``MADV_DONTNEED`` on private anonymous
memory gives the next access fresh zero pages, and only the pages the next
embed touches come back. That is a few pages of the keys and output rows for a
short query, so those are dropped whole; the value half of the KV cache stays
(see :func:`key_ranges`).

Both buffers come from ``ggml_aligned_malloc``, which on glibc serves blocks this
size from their own ``mmap``. A page range is advised only when glibc's own
header in front of the buffer says it is such a block, of the size this
context needs, and the range lies inside that block:

- the output buffer's start is ``llama_get_logits`` (the buffer's base);
- the KV cache's start is found once per loaded model by reading, through
  ``/proc/self/mem``, the header slot of each page in large anonymous mappings,
  for a block of exactly the KV size computed from the model's shape.

Reads go through ``/proc/self/mem`` so a mapping that goes away mid-scan is an
``OSError``, never a crash. Any check that fails leaves that buffer alone.
"""

from __future__ import annotations

import ctypes
import logging
import mmap
import os
import struct
import sys
from typing import Any

logger = logging.getLogger("kiro_crew.embeddings")

_PAGE = mmap.PAGESIZE
_MADV_DONTNEED = 4
_IS_MMAPPED = 0x2
_SIZE_BITS = 0x7
_HEADER = 16  # glibc chunk header: prev_size, size
_GGML_ALIGN = 64  # ggml_aligned_malloc's alignment on x86_64 and aarch64
_F16 = 1  # GGML_TYPE_F16, llama.cpp's default KV type
_SCAN_CHUNK = 1 << 20
_MIN_BLOCK = 8 << 20  # smaller buffers are not worth an advice


def supported() -> bool:
    """64-bit Linux on glibc, the only allocator whose block header is read here."""
    if not sys.platform.startswith("linux") or ctypes.sizeof(ctypes.c_void_p) != 8:
        return False
    try:
        return os.confstr("CS_GNU_LIBC_VERSION").startswith("glibc")  # type: ignore[union-attr]
    except (ValueError, OSError, AttributeError):
        return False


def _header(fd: int, ptr: int) -> "tuple[int, int] | None":
    """glibc's (prev_size, size) words in front of user pointer *ptr*, or None."""
    try:
        raw = os.pread(fd, _HEADER, ptr - _HEADER)
    except OSError:
        return None
    if len(raw) != _HEADER:
        return None
    return struct.unpack("<QQ", raw)  # type: ignore[return-value]


def mmapped_block(fd: int, ptr: int, min_bytes: int, max_bytes: int) -> "tuple[int, int] | None":
    """The page range ``[first full page after ptr, last full page)`` of glibc's mmap block at *ptr*.

    None unless both of glibc's headers agree it is one ``mmap`` block: the one in
    front of *ptr* is marked mmapped and points back to a page start, the one at
    that page start is marked mmapped with a length that, rounded up to a page,
    covers the first, and the block holds between *min_bytes* and *max_bytes* usable bytes.
    The page that holds the headers is never in the range.
    """
    words = _header(fd, ptr)
    if words is None:
        return None
    lead, size = words
    if not size & _IS_MMAPPED:
        return None
    chunk = ptr - _HEADER
    start, end = chunk - lead, chunk + (size & ~_SIZE_BITS)
    usable = end - ptr
    if start % _PAGE or not min_bytes <= usable <= max_bytes:
        return None
    outer = (0, size) if start == chunk else _header(fd, start + _HEADER)
    if outer is None or outer[0] != 0 or not outer[1] & _IS_MMAPPED:
        return None
    # Newer glibc releases leave the trailing word out of an mmapped chunk's size,
    # so the mapping is the size rounded up to a page, and the advised range ends
    # at the last whole page inside the chunk.
    span = ((outer[1] & ~_SIZE_BITS) + _PAGE - 1) // _PAGE * _PAGE
    if start != chunk and end > start + span:
        return None
    lo = (ptr + _PAGE - 1) // _PAGE * _PAGE
    hi = end // _PAGE * _PAGE
    return (lo, hi) if hi > lo else None


def _anonymous_mappings(min_len: int) -> "list[tuple[int, int]]":
    ranges: list[tuple[int, int]] = []
    try:
        with open("/proc/self/maps", encoding="utf-8", errors="replace") as maps:
            for line in maps:
                parts = line.split()
                # Private read-write with no name: where glibc puts its mmap blocks.
                if len(parts) != 5 or parts[1] != "rw-p":
                    continue
                lo, hi = (int(x, 16) for x in parts[0].split("-"))
                if hi - lo >= min_len:
                    ranges.append((lo, hi))
    except (OSError, ValueError):
        return []
    return ranges


def find_block(fd: int, nbytes: int) -> "tuple[int, int, int] | None":
    """``(ptr, lo, hi)`` of the one ggml block of exactly *nbytes* bytes, or None.

    A ggml buffer's user pointer is the first 64-byte boundary after glibc's
    header at a page start, so only that slot of each page is read. A second
    match is refused: the block is not known then.
    """
    slack = 2 * _PAGE + _GGML_ALIGN
    found: "tuple[int, int, int] | None" = None
    for lo, hi in _anonymous_mappings(nbytes + _GGML_ALIGN):
        base = lo
        while base < hi - nbytes:
            length = min(_SCAN_CHUNK, hi - base)
            try:
                raw = os.pread(fd, length, base)
            except OSError:
                raw = b""
            for off in range(0, len(raw) - _GGML_ALIGN + 1, _PAGE):
                _, size = struct.unpack_from("<QQ", raw, off + _GGML_ALIGN - _HEADER)
                if not size & _IS_MMAPPED:
                    continue
                ptr = base + off + _GGML_ALIGN
                block = mmapped_block(fd, ptr, nbytes, nbytes + slack)
                if block is None:
                    continue
                if found is not None:
                    return None
                found = (ptr, *block)
            base += length
    return found


def _kv_shape(llm: Any, native: Any) -> "tuple[int, int, int] | None":
    """``(layers, key bytes, value bytes)`` per layer of the context's f16 KV cache, or None."""
    params = getattr(llm, "context_params", None)
    if getattr(params, "type_k", _F16) != _F16 or getattr(params, "type_v", _F16) != _F16:
        return None
    model = getattr(getattr(llm, "_model", None), "model", None)
    ctx = getattr(getattr(llm, "_ctx", None), "ctx", None)
    metadata = getattr(llm, "metadata", None)
    if model is None or ctx is None or not isinstance(metadata, dict):
        return None
    arch = str(metadata.get("general.architecture") or "")
    n_head = int(native.llama_model_n_head(model))
    if not arch or n_head <= 0:
        return None
    head = int(native.llama_model_n_embd(model)) // n_head
    k_len = int(metadata.get(f"{arch}.attention.key_length") or head)
    v_len = int(metadata.get(f"{arch}.attention.value_length") or head)
    cells = int(native.llama_n_ctx(ctx)) * int(native.llama_model_n_head_kv(model)) * 2
    return int(native.llama_model_n_layer(model)), cells * k_len, cells * v_len


def key_ranges(
    ptr: int, hi: int, layers: int, k_bytes: int, v_bytes: int
) -> "list[tuple[int, int]]":
    """The whole pages of each layer's key tensor in a KV block at *ptr* (ends before *hi*).

    llama.cpp allocates the cache one layer after another, key then value. Only
    the keys are given back: a decode writes the first cells of every value row
    (the value cache is stored one channel per row), so a dropped value half
    costs the next embed a page fault per row, about 50 ms for the shipped
    model. A key page is touched only for the cells a decode uses. Were the
    layout ever different, the drop would still be safe, since nothing in the
    block outlives a decode; only that first embed would pay to fault in what it
    touches.
    """
    ranges = []
    for i in range(layers):
        start = ptr + i * (k_bytes + v_bytes)
        lo = (start + _PAGE - 1) // _PAGE * _PAGE
        top = min((start + k_bytes) // _PAGE * _PAGE, hi)
        if top > lo:
            ranges.append((lo, top))
    return ranges


def _output_ptr(llm: Any, native: Any) -> int:
    ctx = getattr(getattr(llm, "_ctx", None), "ctx", None)
    if ctx is None:
        return 0
    logits = native.llama_get_logits(ctx)
    return ctypes.cast(logits, ctypes.c_void_p).value or 0


def _advise(ranges: "list[tuple[int, int]]") -> int:
    libc = ctypes.CDLL(None, use_errno=True)
    madvise = libc.madvise
    madvise.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    madvise.restype = ctypes.c_int
    done = 0
    for lo, hi in ranges:
        if madvise(lo, hi - lo, _MADV_DONTNEED) == 0:
            done += hi - lo
    return done


def locate_kv(llm: Any) -> None:
    """Find and remember the KV cache block of an in-process model. Call WITHOUT the
    inference lock: the scan reads a few hundred MiB and the block never moves while
    the context lives. Idempotent; a model whose block is not found is not scanned again."""
    if hasattr(llm, "kiro_crew_kv_block") or not supported():
        return
    block: "tuple[int, int, int, list[tuple[int, int]]] | None" = None
    try:
        from llama_cpp import llama_cpp as native  # vendored copy, already imported

        shape = _kv_shape(llm, native)
        nbytes = shape[0] * (shape[1] + shape[2]) if shape else 0
        if shape and nbytes >= _MIN_BLOCK:
            fd = os.open("/proc/self/mem", os.O_RDONLY)
            try:
                found = find_block(fd, nbytes)
            finally:
                os.close(fd)
            if found is not None:
                block = (*found, key_ranges(found[0], found[2], *shape))
    except Exception:  # noqa: BLE001 - not found means the KV cache stays resident
        logger.debug("Could not find the embedding KV cache", exc_info=True)
    try:
        llm.kiro_crew_kv_block = block
    except AttributeError:  # an object that takes no attributes keeps its KV cache
        pass


def drop_context_buffers(llm: Any) -> int:
    """Give back the key cache and output buffer pages of a loaded, idle model.

    Call holding the inference lock, so no decode runs or moves the output buffer.
    Returns the bytes advised (0 when nothing was safe to drop).
    """
    if not supported():
        return 0
    ranges: list[tuple[int, int]] = []
    try:
        fd = os.open("/proc/self/mem", os.O_RDONLY)
    except OSError:  # a /proc the sandbox masks: the buffers stay, the rest still counts
        return 0
    try:
        kv = getattr(llm, "kiro_crew_kv_block", None)
        if kv is not None:
            ptr, lo, hi, keys = kv
            # Same header as when found: the context, and so its block, is still the one.
            # (hi is the last whole page; the chunk itself may end up to a page past it.)
            if mmapped_block(fd, ptr, hi - ptr, hi - ptr + _PAGE - 1) == (lo, hi):
                clear = getattr(getattr(llm, "_ctx", None), "kv_cache_clear", None)
                if callable(clear):
                    clear()  # the prefix cache restores its cells from its saved copy
                    ranges.extend(r for r in keys if lo <= r[0] < r[1] <= hi)
        try:
            from llama_cpp import llama_cpp as native  # vendored copy, already imported

            out = _output_ptr(llm, native)
        except Exception:  # noqa: BLE001 - keep the output buffer
            out = 0
        if out:
            block = mmapped_block(fd, out, _MIN_BLOCK, 1 << 40)
            if block is not None:
                ranges.append(block)
    finally:
        os.close(fd)
    return _advise(ranges) if ranges else 0
