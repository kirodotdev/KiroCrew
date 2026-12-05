"""A recall query decodes only its own tokens after the cached instruction prefix.

``install_query_prefix_cache`` wraps a loaded model's ``create_embedding``: a single
text that starts with the Qwen3 query instruction reuses the instruction's KV cells
and decodes only the rest; anything else runs the binding's full path unchanged.

The fake runtime below is causal: a sequence's vector is a function of every token
it holds in the cache, in position order, so a wrong prefix, a stale tail or a
wrong position gives a different vector. ``TestRealModel`` runs only when
``KIROCREW_TEST_EMBED_MODEL`` names a GGUF file and the vendored runtime loads; it
compares the two paths on the real model.
"""

from __future__ import annotations

import gc
import os
import pathlib
import struct
import sys
import threading
import time
import types
import weakref

import pytest

from kiro_crew import embeddings as embeddings_mod
from kiro_crew.embeddings import LlamaCppEmbedder
from kiro_crew.embeddings_model import query_instruction_text
from kiro_crew.embeddings_prefix import install_query_prefix_cache
from kiro_crew.testing.wait import default_timeout

_LAST = embeddings_mod._POOLING_TYPE_LAST


class _Runtime:
    """A causal model behind a KV cache; one decode at a time or it fails the test."""

    def __init__(self) -> None:
        self.kv: dict[int, list[int]] = {}
        self.pooled: dict[int, list[float]] = {}
        self.decodes: list[tuple[int, int]] = []  # (first position, tokens)
        self.restores = 0
        self.fail_next_tail = False
        self.busy = False
        self.overlaps = 0

    def clear(self) -> None:
        self.kv.clear()

    def decode(self, batch: "_Batch") -> int:
        if self.busy:
            self.overlaps += 1
        self.busy = True
        try:
            time.sleep(0)  # let another thread in, if anything lets it
            if self.fail_next_tail and batch.pos[0] > 0:
                self.fail_next_tail = False
                return 1
            self.decodes.append((batch.pos[0], len(batch.tokens)))
            self.pooled = {}
            cells = self.kv.setdefault(0, [])
            for tok, pos in zip(batch.tokens, batch.pos):
                assert pos == len(cells), "positions must continue the cached sequence"
                cells.append(tok)
            self.pooled[0] = [
                float(len(cells)),
                float(sum(cells)),
                float(cells[-1]),
                float(sum(t * (k + 1) for k, t in enumerate(cells))),
            ]
            return 0
        finally:
            self.busy = False

    def seq_rm(self, seq: int, p0: int, p1: int) -> bool:
        assert p1 == -1
        self.kv[seq] = self.kv.get(seq, [])[:p0]
        return True


class _Batch:
    def __init__(self) -> None:
        self.tokens: list[int] = []
        self.pos: list[int] = []

    def set_batch(self, tokens, n_past: int, logits_all: bool) -> None:
        assert logits_all is True
        self.tokens = list(tokens)
        self.pos = [n_past + i for i in range(len(tokens))]
        self.batch = self

    def reset(self) -> None:
        self.tokens, self.pos = [], []


class _Ctx:
    def __init__(self, runtime: _Runtime) -> None:
        self.ctx = "ctx-handle"
        self.memory = "mem-handle"
        self._runtime = runtime

    def kv_cache_clear(self) -> None:
        self._runtime.clear()


class _Llama:
    """The binding's surface the fast path reads; ``create_embedding`` is the full path."""

    def __init__(self, runtime: _Runtime, *, n_batch: int = 2048, bound: int | None = 128) -> None:
        self.runtime = runtime
        self.n_batch = n_batch
        self.model_path = "model.gguf"
        self._ctx = _Ctx(runtime)
        self._batch = _Batch()
        if bound is not None:
            self.kiro_crew_max_decode_tokens = bound
        self.full_calls = 0

    def tokenize(self, raw: bytes) -> list[int]:
        return list(raw) + [0]  # an end token, like Qwen3's appended EOS

    def n_embd(self) -> int:
        return 4

    def pooling_type(self) -> int:
        return _LAST

    def create_embedding(self, input, model=None):  # noqa: A002 - the binding's signature
        self.full_calls += 1
        texts = input if isinstance(input, list) else [input]
        data = []
        for i, text in enumerate(texts):
            self._ctx.kv_cache_clear()
            tokens = self.tokenize(text.encode("utf-8"))[: self.n_batch]
            step = getattr(self, "kiro_crew_max_decode_tokens", None) or len(tokens)
            for start in range(0, len(tokens), step):
                self._batch.set_batch(tokens[start : start + step], start, True)
                assert self.runtime.decode(self._batch) == 0
            data.append(
                {"object": "embedding", "embedding": list(self.runtime.pooled[0]), "index": i}
            )
        self._ctx.kv_cache_clear()
        return {"object": "list", "data": data, "model": model or self.model_path, "usage": {}}


def _native(runtime: _Runtime, *, drop: str | None = None) -> types.ModuleType:
    native = types.ModuleType("llama_cpp.llama_cpp")

    def get_size(ctx, seq):
        return 4 * len(runtime.kv.get(seq, []))

    def get_data(ctx, dst, size, seq):
        raw = struct.pack(f"<{len(runtime.kv.get(seq, []))}i", *runtime.kv.get(seq, []))
        for i, b in enumerate(raw):
            dst[i] = b
        return len(raw)

    def set_data(ctx, src, size, seq):
        runtime.restores += 1
        runtime.kv[seq] = list(struct.unpack(f"<{size // 4}i", bytes(src[:size])))
        return size

    calls = {
        "llama_decode": lambda ctx, batch: runtime.decode(batch),
        "llama_get_embeddings_seq": lambda ctx, seq: runtime.pooled.get(seq),
        "llama_memory_seq_rm": lambda mem, seq, p0, p1: runtime.seq_rm(seq, p0, p1),
        "llama_state_seq_get_size": get_size,
        "llama_state_seq_get_data": get_data,
        "llama_state_seq_set_data": set_data,
    }
    for name, fn in calls.items():
        if name != drop:
            setattr(native, name, fn)
    return native


def _use_native(monkeypatch, native: types.ModuleType) -> None:
    package = types.ModuleType("llama_cpp")
    package.llama_cpp = native  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "llama_cpp", package)
    monkeypatch.setitem(sys.modules, "llama_cpp.llama_cpp", native)


@pytest.fixture
def model(monkeypatch):
    runtime = _Runtime()
    _use_native(monkeypatch, _native(runtime))
    llm = _Llama(runtime)
    assert install_query_prefix_cache(llm) is True
    return llm


def _full(llm: _Llama, text: str) -> list[float]:
    return type(llm).create_embedding(llm, [text])["data"][0]["embedding"]


def _fast(llm: _Llama, text: str) -> list[float]:
    return llm.create_embedding([text])["data"][0]["embedding"]


QUERIES = [
    "",
    " ",
    "\n",
    "x",
    "what did we decide about the index",
    "关于 kiro 的决定",
    "mixed 中文 and English 🚀",
    "Query: nested Instruct: text",
    "a" * 300,  # a tail longer than the 128-token bound
]


class TestSameVectors:
    def test_every_query_matches_the_full_path(self, model: _Llama) -> None:
        for q in QUERIES:
            text = query_instruction_text(q)
            fast = _fast(model, text)
            assert model.kiro_crew_query_prefix.resident, q
            assert fast == _full(model, text), q

    def test_the_prefix_is_decoded_once_and_each_query_decodes_only_its_tail(
        self, model: _Llama
    ) -> None:
        k = len(model.kiro_crew_query_prefix.tokens)
        for q in ("one", "two", "three"):
            _fast(model, query_instruction_text(q))
        assert [d for d in model.runtime.decodes if d[0] == 0] == [(0, k)]
        assert all(d[0] == k for d in model.runtime.decodes[1:])
        assert model.full_calls == 0

    def test_a_query_cut_at_the_logical_batch_matches(self, monkeypatch) -> None:
        runtime = _Runtime()
        _use_native(monkeypatch, _native(runtime))
        llm = _Llama(runtime, n_batch=200, bound=64)
        assert install_query_prefix_cache(llm)
        text = query_instruction_text("b" * 500)
        assert _fast(llm, text) == _full(llm, text)
        assert llm.full_calls == 1  # only the reference call above

    def test_documents_between_queries_restore_the_saved_prefix(self, model: _Llama) -> None:
        q1, q2 = query_instruction_text("first"), query_instruction_text("second")
        expected = [_full(model, q1), _full(model, "a stored memory"), _full(model, q2)]
        got = [_fast(model, q1), _fast(model, "a stored memory"), _fast(model, q2)]
        assert got == expected
        assert model.runtime.restores == 1
        k = len(model.kiro_crew_query_prefix.tokens)
        assert model.runtime.decodes.count((0, k)) == 1

    def test_documents_and_batches_take_the_full_path(self, model: _Llama) -> None:
        before = model.full_calls
        model.create_embedding(["a stored memory"])
        model.create_embedding([query_instruction_text("a"), query_instruction_text("b")])
        assert model.full_calls == before + 2


class _MergingLlama(_Llama):
    """A tokenizer that merges the instruction's last byte with a following ``§``.

    The text still starts with the instruction, but its tokens no longer start
    with the cached prefix: the prefix's last token is replaced, as a BPE merge
    across the boundary would replace it.
    """

    MERGED = 999

    def tokenize(self, raw: bytes) -> list[int]:
        tokens = super().tokenize(raw)
        marker = list("§".encode("utf-8"))
        for i in range(1, len(tokens) - len(marker) + 1):
            if tokens[i : i + len(marker)] == marker:
                return tokens[: i - 1] + [self.MERGED] + tokens[i + len(marker) :]
        return tokens


class TestFallback:
    def test_a_query_whose_tokens_leave_the_prefix_takes_the_full_path(self, monkeypatch) -> None:
        runtime = _Runtime()
        _use_native(monkeypatch, _native(runtime))
        llm = _MergingLlama(runtime)
        assert install_query_prefix_cache(llm)
        k = len(llm.kiro_crew_query_prefix.tokens)
        _fast(llm, query_instruction_text("warm"))  # the prefix is now resident
        text = query_instruction_text("§ merged at the boundary")
        tokens = llm.tokenize(text.encode("utf-8"))
        assert text.startswith(llm.kiro_crew_query_prefix.text)
        assert tokens[:k] != llm.kiro_crew_query_prefix.tokens
        before = llm.full_calls
        assert _fast(llm, text) == _full(llm, text)
        assert llm.full_calls == before + 2  # the wrapper's full path, then the reference

    def test_a_failed_decode_falls_back_to_the_full_path(self, model: _Llama) -> None:
        text = query_instruction_text("will fail")
        _fast(model, query_instruction_text("warm"))
        model.runtime.fail_next_tail = True
        assert _fast(model, text) == _full(model, text)
        assert model.full_calls == 2  # the fallback and the reference
        nxt = query_instruction_text("after the failure")
        assert _fast(model, nxt) == _full(model, nxt)

    @pytest.mark.parametrize(
        "missing",
        [
            "llama_memory_seq_rm",
            "llama_state_seq_set_data",
            "llama_state_seq_get_data",
            "llama_state_seq_get_size",
            "llama_get_embeddings_seq",
            "llama_decode",
        ],
    )
    def test_a_binding_without_a_native_call_keeps_the_full_path(
        self, monkeypatch, missing: str
    ) -> None:
        runtime = _Runtime()
        _use_native(monkeypatch, _native(runtime, drop=missing))
        llm = _Llama(runtime)
        assert install_query_prefix_cache(llm) is False
        assert "create_embedding" not in vars(llm)

    def test_no_bounded_decode_no_cache(self, monkeypatch) -> None:
        runtime = _Runtime()
        _use_native(monkeypatch, _native(runtime))
        assert install_query_prefix_cache(_Llama(runtime, bound=None)) is False

    def test_other_pooling_no_cache(self, monkeypatch) -> None:
        runtime = _Runtime()
        _use_native(monkeypatch, _native(runtime))
        llm = _Llama(runtime)
        llm.pooling_type = lambda: 1  # type: ignore[method-assign]
        assert install_query_prefix_cache(llm) is False

    def test_no_binding_no_cache(self, monkeypatch) -> None:
        monkeypatch.setitem(sys.modules, "llama_cpp", None)
        assert install_query_prefix_cache(_Llama(_Runtime())) is False


def test_threads_never_share_the_cached_cells(model: _Llama) -> None:
    texts = [query_instruction_text(f"query {i}") for i in range(12)] + [
        f"memory {i}" for i in range(6)
    ]
    expected = {t: _full(model, t) for t in texts}
    errors: list[str] = []

    def worker(seed: int) -> None:
        for n in range(40):
            t = texts[(seed * 7 + n) % len(texts)]
            if _fast(model, t) != expected[t]:
                errors.append(t)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert errors == []
    assert model.runtime.overlaps == 0


def test_a_new_model_gets_its_own_cache_and_the_old_one_is_freed(monkeypatch) -> None:
    runtime = _Runtime()
    _use_native(monkeypatch, _native(runtime))
    old = _Llama(runtime)
    install_query_prefix_cache(old)
    _fast(old, query_instruction_text("warm"))
    assert old.kiro_crew_query_prefix.saved is not None
    new = _Llama(runtime)
    install_query_prefix_cache(new)
    assert new.kiro_crew_query_prefix is not old.kiro_crew_query_prefix
    assert new.kiro_crew_query_prefix.saved is None and not new.kiro_crew_query_prefix.resident
    ref = weakref.ref(old)
    gc.disable()
    try:
        del old
        assert ref() is None, "the wrappers formed a reference cycle"
    finally:
        gc.enable()


def test_the_loaded_model_gets_the_cache(tmp_path: pathlib.Path, monkeypatch) -> None:
    seen: list[object] = []

    class _LoadedLlama:
        def __init__(self, **kwargs) -> None:
            self.metadata = {"general.architecture": "qwen3"}

        def create_embedding(self, texts):
            return {"data": [{"embedding": [0.1] * 1024} for _ in texts]}

    monkeypatch.setattr("kiro_crew.embeddings._load_llama_class", lambda: _LoadedLlama)
    monkeypatch.setattr("kiro_crew.embeddings_llama.install_query_prefix_cache", seen.append)
    path = tmp_path / "model.gguf"
    path.write_bytes(b"g" * (embeddings_mod._GGUF_MIN_BYTES + 100_000))
    embedder = LlamaCppEmbedder(model_path=path)
    try:
        assert embedder.wait_ready(timeout=default_timeout())
        assert len(seen) == 1 and isinstance(seen[0], _LoadedLlama)
    finally:
        embedder.close()


_REAL_MODEL = os.environ.get("KIROCREW_TEST_EMBED_MODEL", "")


@pytest.mark.skipif(
    not (_REAL_MODEL and pathlib.Path(_REAL_MODEL).is_file()),
    reason="set KIROCREW_TEST_EMBED_MODEL to a GGUF embedding model to run",
)
# Two full-context CPU decodes per long query: about 100-120 s on a 4-core host,
# so the suite's 120 s default would cut it short under load.
@pytest.mark.timeout(600)
class TestRealModel:
    def test_queries_and_documents_match_the_full_path(self) -> None:
        llama_cls = embeddings_mod._load_llama_class()
        if llama_cls is None:
            pytest.skip("vendored llama.cpp runtime unavailable on this host")
        path = pathlib.Path(_REAL_MODEL)
        policy = embeddings_mod._model_context_policy(path)
        llm = llama_cls(
            model_path=str(path),
            embedding=True,
            pooling_type=_LAST,
            n_ctx=policy.n_ctx,
            n_batch=policy.n_batch,
            n_ubatch=policy.n_ubatch,
            n_threads=4,
            n_threads_batch=4,
            n_seq_max=embeddings_mod._MAX_EMBED_BATCH_TEXTS,
            verbose=False,
        )
        embeddings_mod._install_metadata_kv_clear(llm)
        assert embeddings_mod._install_bounded_decode(llm)
        assert install_query_prefix_cache(llm)
        full = type(llm).create_embedding

        def vec(fn, text: str) -> bytes:
            data = fn([text])["data"][0]["embedding"]
            return struct.pack(f"{len(data)}f", *data)

        docs = ["We decided to keep the index behind a flag.", "云山海的测试失败了。", "x" * 3000]
        docs_before = [vec(lambda t: full(llm, t), d) for d in docs]
        words = "memory gateway session vector index transcript slot crew".split()
        tails = QUERIES + [
            " ".join(words[i % len(words)] for i in range(1300)),  # past one micro-batch
            "云山海风火木水金石光雪雨星月河林花草" * 300,  # cut at the logical batch
        ]
        for i, tail in enumerate(tails):
            text = query_instruction_text(tail)[: embeddings_mod._MAX_EMBED_CHARS]
            fast = vec(llm.create_embedding, text)
            assert llm.kiro_crew_query_prefix.resident, tail[:40]
            assert fast == vec(lambda t: full(llm, t), text), tail[:40]
            llm.create_embedding([docs[i % len(docs)]])
        assert [vec(llm.create_embedding, d) for d in docs] == docs_before
        llm.close()
