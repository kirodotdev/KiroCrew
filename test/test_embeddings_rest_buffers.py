"""A rested embedding model also gives back its key cache and output buffer pages.

Only a glibc mmap block whose header matches the buffer is advised, and only the
pages after the header. Anything else (a small heap chunk, a block of another
size, two candidates) is left alone. With a real model the vectors after a drop
are byte-identical.
"""

from __future__ import annotations

import contextlib
import ctypes
import mmap
import os
import pathlib
import struct
import sys
import types

import pytest

from kiro_crew import embeddings_rest_buffers as bufs
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

if not bufs.supported():  # before the libc bindings below, which only glibc has
    pytest.skip("64-bit Linux on glibc only", allow_module_level=True)

_LIBC = ctypes.CDLL(None)
_LIBC.malloc.restype = ctypes.c_void_p
_LIBC.malloc.argtypes = [ctypes.c_size_t]
_LIBC.free.argtypes = [ctypes.c_void_p]
_LIBC.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
_SIZE = 40 << 20  # above glibc's largest mmap threshold, as the KV and output buffers are


@contextlib.contextmanager
def _glibc_block(nbytes: int, fill: int):
    """A mapping laid out as glibc lays out ``posix_memalign(64, nbytes)`` served by mmap.

    Built by hand: a real allocation of this size can come from glibc's heap when the
    heap has that much free, and then it is (rightly) not a block.
    """
    page = mmap.PAGESIZE
    length = (nbytes + 64 + 16 + page - 1) // page * page
    # Private and anonymous, as glibc maps it (a plain mmap.mmap(-1) is shared).
    with mmap.mmap(-1, length, flags=mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS) as view:
        view[0:16] = struct.pack("<QQ", 0, length | 2)
        view[48:64] = struct.pack("<QQ", 48, (length - 48) | 2)
        view[64 : 64 + nbytes] = bytes([fill]) * nbytes
        yield ctypes.addressof(ctypes.c_char.from_buffer(view)) + 64


def _resident_pages(lo: int, hi: int) -> int:
    vec = ctypes.create_string_buffer((hi - lo) // mmap.PAGESIZE)
    assert _LIBC.mincore(lo, hi - lo, vec) == 0
    return sum(b & 1 for b in vec.raw)


def _where(fd: int, ptr: int) -> str:
    """What the scan saw around *ptr*, for a failure message."""
    vma = [
        line.strip()
        for line in open("/proc/self/maps", encoding="utf-8")
        if int(line.split("-")[0], 16) <= ptr < int(line.split()[0].split("-")[1], 16)
    ]
    page = ptr - ptr % mmap.PAGESIZE
    try:
        header = struct.unpack("<8Q", os.pread(fd, 64, page))
    except OSError as exc:
        header = repr(exc)
    return f"ptr={ptr:#x} page={page:#x} header={header} vma={vma} matches={bufs._anonymous_mappings(_SIZE)}"


@pytest.fixture
def mem_fd():
    fd = os.open("/proc/self/mem", os.O_RDONLY)
    yield fd
    os.close(fd)


def test_a_block_of_the_exact_size_is_found_and_its_pages_go_back_as_zeros(mem_fd):
    with _glibc_block(_SIZE, 0xAB) as ptr:
        found = bufs.find_block(mem_fd, _SIZE)
        assert found is not None and found[0] == ptr, _where(mem_fd, ptr)
        _, lo, hi = found
        assert (
            # The last page may be partial and is then kept, so hi can stop short of the end.
            lo > ptr
            and hi > ptr + _SIZE - mmap.PAGESIZE
            and _resident_pages(lo, hi) == (hi - lo) // mmap.PAGESIZE
        )
        assert bufs._advise([(lo, hi)]) == hi - lo
        assert _resident_pages(lo, hi) == 0
        assert ctypes.string_at(ptr, lo - ptr) == b"\xab" * (lo - ptr)  # the header page stays
        assert ctypes.string_at(lo, 4096) == b"\0" * 4096


def test_no_block_or_two_blocks_of_the_size_are_not_a_match(mem_fd):
    assert bufs.find_block(mem_fd, _SIZE + 3 * mmap.PAGESIZE) is None
    with _glibc_block(_SIZE, 1), _glibc_block(_SIZE, 2):
        assert bufs.find_block(mem_fd, _SIZE) is None


def test_a_header_lookalike_in_plain_memory_is_not_a_block(mem_fd):
    private = mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS
    with mmap.mmap(-1, _SIZE + 2 * mmap.PAGESIZE, flags=private) as view:
        # A size word with the mmapped bit set, but no block ends where it says.
        view[48:64] = struct.pack("<QQ", 48, (_SIZE + 123) | 2)
        base = ctypes.addressof(ctypes.c_char.from_buffer(view))
        assert bufs.mmapped_block(mem_fd, base + 64, _SIZE, _SIZE * 2) is None
        assert bufs.find_block(mem_fd, _SIZE) is None


@pytest.mark.parametrize("tail", [0, 16])  # glibc releases differ in what the size counts
def test_a_block_ends_at_its_last_whole_page(mem_fd, tail):
    page = mmap.PAGESIZE
    length = _SIZE + page
    with mmap.mmap(-1, length + page) as view:
        view[0:16] = struct.pack("<QQ", 0, (length - tail) | 2)
        view[48:64] = struct.pack("<QQ", 48, (length - 48 - tail) | 2)
        base = ctypes.addressof(ctypes.c_char.from_buffer(view))
        block = bufs.mmapped_block(mem_fd, base + 64, _SIZE, _SIZE + 2 * page)
        assert block == (base + page, base + (length - tail) // page * page)
        llm = _Llm()
        llm.kiro_crew_kv_block = (base + 64, *block, [block])  # type: ignore[attr-defined]
        assert bufs.drop_context_buffers(llm) == block[1] - block[0]  # the recheck still matches
        view[0:16] = struct.pack("<QQ", 0, (length - page) | 2)  # too short to hold the block
        assert bufs.mmapped_block(mem_fd, base + 64, _SIZE, _SIZE + 2 * page) is None


def test_a_small_heap_chunk_is_not_a_block(mem_fd):
    ptr = _LIBC.malloc(4096)
    try:
        assert bufs.mmapped_block(mem_fd, ptr, 0, 1 << 40) is None
    finally:
        _LIBC.free(ptr)


class _Ctx:
    def __init__(self) -> None:
        self.ctx = None
        self.cleared = 0

    def kv_cache_clear(self) -> None:
        self.cleared += 1


class _Llm:
    def __init__(self) -> None:
        self._ctx = _Ctx()


def test_drop_clears_the_kv_cells_first_and_skips_a_moved_block(mem_fd):
    with _glibc_block(_SIZE, 0x5A) as ptr:
        llm = _Llm()
        found = bufs.find_block(mem_fd, _SIZE)
        assert found is not None
        _, lo, hi = found
        keys = bufs.key_ranges(ptr, hi, 4, 5 << 20, 5 << 20)
        llm.kiro_crew_kv_block = (*found, keys)  # type: ignore[attr-defined]
        assert bufs.drop_context_buffers(llm) == sum(b - a for a, b in keys)
        assert llm._ctx.cleared == 1
        assert all(_resident_pages(a, b) == 0 for a, b in keys)
        assert _resident_pages(keys[0][1], keys[1][0]) > 0  # the first layer's values stay
        llm.kiro_crew_kv_block = (ptr, lo, hi + mmap.PAGESIZE, keys)  # type: ignore[attr-defined]
        assert bufs.drop_context_buffers(llm) == 0 and llm._ctx.cleared == 1


_LAYERS, _HEAD, _N_CTX = 4, 128, 20480  # 4 layers x (5 + 5) MiB of f16 keys and values == _SIZE


class _ShapedLlm(_Llm):
    """The attributes of the vendored ``Llama`` the KV shape is read from."""

    def __init__(self, type_k: int = 1) -> None:
        super().__init__()
        self._ctx.ctx = object()
        self._model = types.SimpleNamespace(model=object())
        self.context_params = types.SimpleNamespace(type_k=type_k, type_v=1)
        self.metadata = {"general.architecture": "qwen3", "qwen3.attention.key_length": _HEAD}


def _native(logits: int = 0) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        llama_model_n_head=lambda model: 16,
        llama_model_n_embd=lambda model: 16 * _HEAD,
        llama_model_n_head_kv=lambda model: 1,
        llama_model_n_layer=lambda model: _LAYERS,
        llama_n_ctx=lambda ctx: _N_CTX,
        llama_get_logits=lambda ctx: ctypes.c_void_p(logits),
    )


def test_the_kv_shape_comes_from_the_model_and_only_an_f16_cache_has_one():
    native = _native()
    assert bufs._kv_shape(_ShapedLlm(), native) == (_LAYERS, 5 << 20, 5 << 20)
    assert bufs._kv_shape(_ShapedLlm(type_k=8), native) is None  # q8_0 keys
    assert bufs._kv_shape(_Llm(), native) is None  # no model or context to read
    unnamed = _ShapedLlm()
    unnamed.metadata = {}
    assert bufs._kv_shape(unnamed, native) is None


def test_a_models_kv_block_and_output_buffer_are_found_and_dropped(mem_fd, monkeypatch):
    with _glibc_block(_SIZE, 0x11) as kv, _glibc_block(16 << 20, 0x22) as out:
        native = _native(logits=out)
        monkeypatch.setitem(sys.modules, "llama_cpp", types.SimpleNamespace(llama_cpp=native))
        llm = _ShapedLlm()
        bufs.locate_kv(llm)
        ptr, lo, hi, keys = llm.kiro_crew_kv_block  # type: ignore[attr-defined]
        assert ptr == kv and len(keys) == _LAYERS
        out_block = bufs.mmapped_block(mem_fd, out, 16 << 20, 1 << 40)
        assert out_block is not None
        freed = bufs.drop_context_buffers(llm)
        assert freed == sum(b - a for a, b in keys) + out_block[1] - out_block[0]
        assert llm._ctx.cleared == 1 and _resident_pages(*out_block) == 0


def test_nothing_is_read_or_dropped_off_glibc_linux(monkeypatch):
    monkeypatch.setattr(bufs.sys, "platform", "darwin")
    assert not bufs.supported()
    llm = _ShapedLlm()
    bufs.locate_kv(llm)
    assert not hasattr(llm, "kiro_crew_kv_block")
    assert bufs.drop_context_buffers(llm) == 0


def test_an_unreadable_header_is_not_a_block(mem_fd):
    assert bufs.mmapped_block(mem_fd, mmap.PAGESIZE, 0, 1 << 40) is None  # page 0 is never mapped


def test_key_ranges_are_the_whole_pages_of_each_layers_keys():
    page = mmap.PAGESIZE
    ptr = 10 * page + 64
    ranges = bufs.key_ranges(ptr, ptr + 3 * 8 * page, 3, 4 * page, 4 * page)
    assert ranges == [(11 * page, 14 * page), (19 * page, 22 * page), (27 * page, 30 * page)]


def test_a_model_without_a_runtime_context_is_not_scanned():
    llm = _Llm()
    bufs.locate_kv(llm)
    assert llm.kiro_crew_kv_block is None  # type: ignore[attr-defined]
    assert bufs.drop_context_buffers(llm) == 0


_REAL_MODEL = os.environ.get("KIROCREW_TEST_EMBED_MODEL", "")


@pytest.mark.skipif(not _REAL_MODEL, reason="set KIROCREW_TEST_EMBED_MODEL to a GGUF")
def test_real_model_vectors_are_unchanged_after_the_buffers_go(tmp_path):
    import kiro_crew.embeddings as embeddings_mod
    from kiro_crew.embeddings_model import query_instruction_text

    emb = embeddings_mod.LlamaCppEmbedder(model_path=pathlib.Path(_REAL_MODEL))
    try:
        assert emb.wait_ready(timeout=FALLBACK_TIMEOUT_SECS)
        texts = [query_instruction_text("where did we put the deploy notes"), "a stored note " * 40]
        before = [emb.embed(t) for t in texts]
        llm = emb._llm
        bufs.locate_kv(llm)
        assert llm.kiro_crew_kv_block is not None
        with emb._lock:
            freed = bufs.drop_context_buffers(llm)
        keys = llm.kiro_crew_kv_block[3]
        assert freed >= sum(b - a for a, b in keys) > 0
        assert all(_resident_pages(a, b) == 0 for a, b in keys)
        after = [emb.embed(t) for t in texts]
        assert after == before
    finally:
        emb.close()
