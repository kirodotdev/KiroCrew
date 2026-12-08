"""Keep the recall-query instruction's KV cache, so a query decodes only its own tokens.

A memory-recall query for the bundled Qwen3 model is embedded as
``Instruct: <task>\\nQuery:<text>`` (:func:`kiro_crew.embeddings_model.query_instruction_text`).
The instruction is 18 of a typical query's 31 tokens, and the decode costs about
the same per token, so most of a query's time goes to the same 18 tokens every
call. The model is causal: those tokens' keys and values do not depend on the
text after them. This module decodes them once, keeps their cache cells in
sequence 0, and for each later query removes the previous query's cells and
decodes only the new tail at positions after the prefix. Last-token pooling
reads the tail's last token, which has seen the same cached prefix.

The prefix and the tail run as two micro-batches instead of one. On the shipped
model and the vendored linux_x86_64 CPU runtime the vector is still byte-identical
to a full decode, because each token's row is computed on its own
(``test_embed_query_prefix.py::TestRealModel``). A backend that groups rows
differently could move the last bits, so the test is the check to re-run there.

Every other embed (a document, a batch, any text not starting with the
instruction) runs the binding's own ``create_embedding`` unchanged. That path
clears the whole KV cache, prefix included; the next query restores it from a saved copy of its sequence state (about 2 MB for the
shipped model) instead of decoding it again.

Installed on the model instance like :func:`kiro_crew.embeddings_llama._install_bounded_decode`,
only for a causal, cached, last-token-pooled context whose binding has every
native call used here. One lock covers both paths, so the cached cells are never
touched by two threads at once. A reloaded model is a new instance with no cache.
Any error falls back to the full path, which clears the cache first.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import weakref
from typing import Any

from kiro_crew.embeddings_model import query_instruction_text
from kiro_crew.embeddings_settings import _POOLING_TYPE_LAST

logger = logging.getLogger("kiro_crew.embeddings")

_NATIVE_CALLS = (
    "llama_decode",
    "llama_get_embeddings_seq",
    "llama_memory_seq_rm",
    "llama_state_seq_get_size",
    "llama_state_seq_get_data",
    "llama_state_seq_set_data",
)
# Query texts after the instruction, chosen to start with each kind of character
# a query can start with. The prefix is the token run every one of them shares,
# so a query whose tokens start differently simply takes the full path.
_PROBE_TAILS = ("a", "A", "1", " a", "-", "中", "\n", "")


class _QueryPrefixCache:
    """The cached prefix of one loaded model. All state is guarded by ``lock``."""

    def __init__(self, llm: object, native: Any, text: str, tokens: "list[int]") -> None:
        # Weak, so the wrappers installed on the model never keep it alive.
        self._llm = weakref.ref(llm)
        self.native = native
        self.text = text
        self.tokens = tokens
        self.lock = threading.Lock()
        self.resident = False
        self.saved: "ctypes.Array[ctypes.c_uint8] | None" = None

    @property
    def llm(self) -> object:
        llm = self._llm()
        if llm is None:
            raise RuntimeError("the model was freed")
        return llm

    def _decode(self, tokens: "list[int]", pos0: int) -> None:
        llm, native = self.llm, self.native
        bound = getattr(llm, "kiro_crew_max_decode_tokens", None)
        step = bound if isinstance(bound, int) and bound > 0 else len(tokens)
        start = 0
        while start < len(tokens):
            part = tokens[start : start + step]
            # Every token an output, as Llama.embed marks them in embedding mode.
            llm._batch.set_batch(part, pos0 + start, True)  # type: ignore[attr-defined]
            code = native.llama_decode(llm._ctx.ctx, llm._batch.batch)  # type: ignore[attr-defined]
            llm._batch.reset()  # type: ignore[attr-defined]
            if code != 0:
                raise RuntimeError(f"llama_decode returned {code}")
            start += len(part)

    def _load_prefix(self) -> None:
        native, ctx = self.native, self.llm._ctx.ctx  # type: ignore[attr-defined]
        self.llm._ctx.kv_cache_clear()  # type: ignore[attr-defined]
        if self.saved is not None:
            if native.llama_state_seq_set_data(ctx, self.saved, len(self.saved), 0) == 0:
                raise RuntimeError("llama_state_seq_set_data restored nothing")
        else:
            self._decode(self.tokens, 0)
            size = int(native.llama_state_seq_get_size(ctx, 0))
            saved = (ctypes.c_uint8 * size)()
            if size <= 0 or native.llama_state_seq_get_data(ctx, saved, size, 0) != size:
                raise RuntimeError("llama_state_seq_get_data saved a partial state")
            self.saved = saved
        self.resident = True

    def embed(self, text: str) -> "tuple[list[float], int] | None":
        """The query's vector and token count, or None when it must take the full path."""
        llm, native = self.llm, self.native
        # The same tokens Llama.embed would decode: tokenize, then truncate to n_batch.
        tokens = llm.tokenize(text.encode("utf-8"))[: llm.n_batch]  # type: ignore[attr-defined]
        k = len(self.tokens)
        if len(tokens) <= k or tokens[:k] != self.tokens:
            return None
        if not self.resident:
            self._load_prefix()
        elif not native.llama_memory_seq_rm(llm._ctx.memory, 0, k, -1):  # type: ignore[attr-defined]
            raise RuntimeError("llama_memory_seq_rm could not drop the previous query")
        self.resident = False  # the cells past the prefix are this query's until it returns
        self._decode(tokens[k:], k)
        ptr = native.llama_get_embeddings_seq(llm._ctx.ctx, 0)  # type: ignore[attr-defined]
        if not ptr:
            raise RuntimeError("llama_get_embeddings_seq returned no vector")
        vector = ptr[: llm.n_embd()]  # type: ignore[attr-defined]
        self.resident = True
        return vector, len(tokens)


def install_query_prefix_cache(llm: object) -> bool:
    """Give a loaded model the query-prefix fast path. True when installed.

    Requires what the fast path relies on: the bounded decode (a causal context with
    a KV cache, see ``_install_bounded_decode``), last-token pooling, the binding's
    batch and context objects, and every native call in ``_NATIVE_CALLS``. Anything
    else keeps the binding's ``create_embedding`` as it is.
    """
    ctx = getattr(llm, "_ctx", None)
    if (
        getattr(llm, "kiro_crew_max_decode_tokens", None) is None
        or ctx is None
        or getattr(ctx, "ctx", None) is None
        or getattr(ctx, "memory", None) is None
        or not callable(getattr(ctx, "kv_cache_clear", None))
        or not callable(getattr(getattr(llm, "_batch", None), "set_batch", None))
        or not callable(getattr(type(llm), "create_embedding", None))
    ):
        return False
    try:
        from llama_cpp import llama_cpp as native  # vendored copy, already imported

        if not all(callable(getattr(native, name, None)) for name in _NATIVE_CALLS):
            return False
        if llm.pooling_type() != _POOLING_TYPE_LAST:  # type: ignore[attr-defined]
            return False
        prefix_text = query_instruction_text("")
        probes = [
            llm.tokenize(query_instruction_text(tail).encode("utf-8"))  # type: ignore[attr-defined]
            for tail in _PROBE_TAILS
        ]
    except Exception:  # noqa: BLE001 - no fast path, the full path still embeds
        logger.debug("Query prefix cache not installed", exc_info=True)
        return False
    shared = 0
    while all(len(p) > shared and p[shared] == probes[0][shared] for p in probes):
        shared += 1
    if shared == 0:
        return False
    cache = _QueryPrefixCache(llm, native, prefix_text, list(probes[0][:shared]))
    # The class's method, not the bound one, so the wrapper holds no reference to the model.
    full_path = type(llm).create_embedding  # type: ignore[attr-defined]
    previous: Any = ctx.kv_cache_clear
    # The binding's own method is called unbound through a weak reference, so the
    # override never holds the context (the metadata clear's override already doesn't).
    unbound = getattr(previous, "__self__", None) is ctx
    if unbound:
        previous = type(ctx).kv_cache_clear
    ctx_ref = weakref.ref(ctx)

    def kv_cache_clear() -> None:
        cache.resident = False
        live = ctx_ref()
        if live is None:
            return
        if unbound:
            previous(live)
        else:
            previous()

    def create_embedding(input, model=None):  # noqa: A002 - the binding's own signature
        texts = input if isinstance(input, list) else [input]
        with cache.lock:
            if len(texts) == 1 and isinstance(texts[0], str) and texts[0].startswith(cache.text):
                try:
                    found = cache.embed(texts[0])
                except Exception:  # noqa: BLE001 - the full path clears and embeds again
                    cache.resident = False
                    logger.debug("Query prefix fast path failed; embedding in full", exc_info=True)
                    found = None
                if found is not None:
                    vector, count = found
                    return {
                        "object": "list",
                        "data": [{"object": "embedding", "embedding": vector, "index": 0}],
                        "model": (
                            model if model is not None else getattr(cache.llm, "model_path", "")
                        ),
                        "usage": {"prompt_tokens": count, "total_tokens": count},
                    }
            return full_path(cache.llm, input, model)

    ctx.kv_cache_clear = kv_cache_clear
    llm.create_embedding = create_embedding  # type: ignore[attr-defined]
    llm.kiro_crew_query_prefix = cache  # type: ignore[attr-defined]
    return True
