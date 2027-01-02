"""In-process embedding client with graceful fallback.

Wraps the shared ``LlamaCppEmbedder`` from ``kiro_crew.embeddings``. Returns
None silently if the embedding model is not yet available — no errors, no
degraded UX. Knowledge and vector memory share one loaded model instance
(~700MB RSS).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import struct
import time
from typing import TYPE_CHECKING

from kiro_crew import embeddings as _embeddings
from kiro_crew.embeddings import PRIORITY_NORMAL
from kiro_crew.executors import run_in_embed_pool
from kiro_crew.knowledge.chunker import CHUNK_OVERLAP, CHUNK_TOKEN_SIZE

if TYPE_CHECKING:
    from kiro_crew.embeddings import EmbeddingBackend

logger = logging.getLogger(__name__)

# Qwen3-Embedding-0.6B (1024d) — dedicated embedding model (not the generative LLM).
# Served in-process via the vendored llama-cpp-python runtime.
DEFAULT_MODEL = "qwen3-embedding:0.6b"
# Retained for config compatibility (knowledge.embed_timeout_secs). The
# in-process backend has no per-request network timeout — the value is stored
# on the embedder but bounds no HTTP call.
TIMEOUT = 10  # seconds
NEGATIVE_CACHE_TTL = 300  # seconds before re-checking failed availability
# Safety bound (chars) on chunk content folded into an item embedding.
_EMBED_CONTENT_BUDGET = (CHUNK_TOKEN_SIZE + CHUNK_OVERLAP) * 10


class InProcessEmbedder:
    """Embed text via the shared EmbeddingBackend. Returns None on any failure."""

    def __init__(
        self,
        model: str | None = None,
        timeout_secs: float = TIMEOUT,
        content_budget: int = _EMBED_CONTENT_BUDGET,
    ):
        # Default the model identity from the active backend so a swapped
        # backend (register_embedding_backend) automatically changes the
        # embed signature and triggers the sig-gated knowledge re-embed.
        self._model_override = model
        # Per-instance content-fold budget (overridable via
        # knowledge.embed_content_budget, see create_embedder_from_config).
        # ``timeout_secs`` is kept for config compatibility only — the
        # in-process runtime has no per-request timeout to apply it to.
        self.timeout_secs = timeout_secs
        self.content_budget = content_budget
        self._available: bool | None = None
        self._last_check: float = 0.0
        # Set by the first vector with no usable direction, which is the one warned
        # about: a model that answers nothing else must not fill the log.
        self._unusable_vector_warned = False

    @property
    def model(self) -> str:
        if self._model_override:
            return self._model_override
        try:
            return self._get_embedder().model_id
        except Exception:
            return DEFAULT_MODEL

    @property
    def dim(self) -> int:
        """Output width of the vectors this embedder produces.

        Read from the active backend, which sets ``dim`` at construction — so
        this costs no model load and is cheap on any startup path. It feeds
        :func:`embed_signature`, which is why it must come from the backend
        rather than from a local literal: a width change at a CONSTANT model id
        (a custom GGUF re-quantized to a different projection, a backend that
        adopts the model's own width) has to move the signature, or same-width
        vectors from the old space keep being served as if nothing changed.
        """
        try:
            return self._get_embedder().dim
        except Exception:
            return _embeddings.bundled_embedding_dim()

    def _get_embedder(self) -> "EmbeddingBackend":
        # Module-attribute lookup (not a from-import of the function) so test
        # patches of kiro_crew.embeddings.get_shared_embedder stay effective.
        return _embeddings.get_shared_embedder()

    def is_available(self) -> bool:
        """True when the in-process embedder can produce vectors right now.

        NEVER blocks: ``embed()`` on a not-yet-loaded backend kicks a
        background model load and returns ``None`` immediately, so this probe
        is cheap even on the event loop. Negative results are cached with a
        TTL so we don't probe every call; positives are re-validated after
        the TTL too (a broken backend must not report available forever).
        """
        cached = self._fresh_cached_availability()
        if cached is not None:
            return cached
        embedder = self._get_embedder()
        can_load = getattr(embedder, "can_load_on_demand", None)
        if embedder.is_ready():
            self._available = True
        elif callable(can_load) and can_load():
            # Not in memory, but an embed will load it. Reported available so a
            # search gets semantic results (its embed waits for the load once)
            # rather than a keyword-only answer. No load is started here: status
            # and listing pages ask this too, and must not pull in ~1 GB.
            self._available = True
        else:
            # Non-blocking probe: kicks a background load if the model file
            # just landed; returns None (→ unavailable) until the load finishes.
            # Bulk class so it never waits for the load (only interactive
            # embeds do).
            vec = embedder.embed("_availability_probe", priority=_embeddings.PRIORITY_BULK)
            self._available = vec is not None
        self._last_check = time.time()
        if not self._available:
            logger.info("Embedding model not yet available — knowledge embeddings disabled")
        return bool(self._available)

    def wait_ready(self, timeout: float | None = None) -> bool:
        """Wait for the shared backend in a synchronous, one-shot flow.

        Normal Knowledge requests use :meth:`is_available` and never block on
        model loading. Benchmarks and other one-shot CLI flows may opt into a
        bounded wait. Backends without a blocking readiness seam retain the
        non-blocking :meth:`~kiro_crew.embeddings.EmbeddingBackend.is_ready`
        fallback required by the public backend contract.
        """
        backend = self._get_embedder()
        wait_ready = getattr(backend, "wait_ready", None)
        ready = wait_ready(timeout=timeout) if callable(wait_ready) else backend.is_ready()
        self._available = bool(ready)
        self._last_check = time.time()
        return self._available

    async def model_resident_async(self) -> bool:
        """True only when the model is in memory now. Never starts a load.

        For bulk corpus work (the watcher's self-heal re-embed). Its embeds use
        the bulk class, which never waits for a load, so a sweep started while
        the model is only loadable would fail every row. It must not start a
        load either: the watcher asks on every pass, so a load here would bring
        back an idle-unloaded model within one watcher interval. The sweep runs
        on a later pass once a search or memory write has loaded the model.
        """
        return self._get_embedder().is_ready()

    async def is_available_async(self) -> bool:
        """Loop-safe :meth:`is_available` — runs the probe off-loop.

        Single greppable offload point for the availability probe: dashboard
        handlers and the knowledge watcher call this instead of each carrying
        its own ``run_in_executor(None, embedder.is_available)`` boilerplate.
        The in-process probe never blocks on I/O, but a ready backend's probe
        embed still burns CPU — keep it on the ``mc-embed`` bulkhead pool.
        """
        # Fast path: cached result within TTL needs no thread hop.
        cached = self._fresh_cached_availability()
        if cached is not None:
            return cached
        return await run_in_embed_pool(self.is_available)

    def availability_without_load(self) -> bool:
        """:meth:`is_available`'s answer as far as it can be given without the model.

        The cached verdict while inside its TTL; else true when the model is in
        memory or an embed would load it. Never probes and never starts a load:
        for a caller that must not touch the model, such as a search with no
        stored vector to score.
        """
        cached = self._fresh_cached_availability()
        if cached is not None:
            return cached
        embedder = self._get_embedder()
        can_load = getattr(embedder, "can_load_on_demand", None)
        return bool(embedder.is_ready() or (callable(can_load) and can_load()))

    def _fresh_cached_availability(self) -> bool | None:
        """The cached verdict while it is inside the TTL, else ``None``.

        A cached ``False`` is checked against the backend's non-blocking
        ``is_ready()`` first, so a model that finishes loading inside the TTL
        is used at once instead of after the TTL runs out.
        """
        if self._available is None or (time.time() - self._last_check) >= NEGATIVE_CACHE_TTL:
            return None
        if not self._available and self._get_embedder().is_ready():
            self._available = True
            self._last_check = time.time()
        return self._available

    def prefetch(self) -> None:
        """Let the shared model start loading before this search's embed. Never blocks.

        Only a hint to the backend (see ``EmbeddingBackend.prefetch``): no result
        changes, and any error is swallowed because the embed that follows makes
        the same attempt and reports it the usual way.
        """
        try:
            self._get_embedder().prefetch()
        except Exception:  # noqa: BLE001
            logger.debug("embedding prefetch failed", exc_info=True)

    def embed(self, text: str, *, priority: int = PRIORITY_NORMAL) -> list[float] | None:
        """Embed a single text. Returns float list or None on failure.

        *priority* is the scheduling class (``PRIORITY_*``) forwarded to the
        shared backend, which orders competing callers on the one in-process
        model and sizes its thread pool per class — corpus loops pass
        ``PRIORITY_BULK`` so they run on the reduced bulk pool and an
        interactive embed is served ahead of them.

        A vector with no usable direction once stored as 32-bit floats (a NaN,
        an infinity, a value too large for 32 bits, or no value that is not
        zero there) is answered as None too. The vector leg of search gives
        such a vector no rank, and a chunk stamped with it would read as
        embedded for good; answered as None, the chunk stays to be embedded and
        the sweep takes it again. The first such vector is logged as a warning,
        later ones at debug level.
        """
        if not text.strip():
            return None
        if not self.is_available():
            return None
        vec = self._get_embedder().embed(text, priority=priority)
        if vec is None:
            # The backend stopped producing vectors (reset/reload failure) —
            # invalidate the cached availability so the next call re-probes
            # instead of reporting available-but-embedding-nothing forever.
            self._available = None
        elif not _has_direction(vec):
            # The model answered, so it stays available.
            if self._unusable_vector_warned:
                logger.debug("An embedding vector with no usable direction is treated as no vector")
            else:
                self._unusable_vector_warned = True
                logger.warning(
                    "The embedding model returned a vector that would be stored with a NaN, "
                    "an infinity or only zeros; it is treated as no vector. Later ones are "
                    "logged at debug level"
                )
            return None
        return vec

    def embed_for_item(
        self,
        title: str,
        summary: str | None,
        content: str | None = None,
        *,
        priority: int = PRIORITY_NORMAL,
    ) -> list[float] | None:
        """Embed title + summary + chunk content for knowledge items.

        *priority* is forwarded to :meth:`embed` (see there); the default keeps
        every existing caller on the normal interactive class.
        """
        parts = [title]
        if summary:
            parts.append(summary)
        if content:
            if len(content) > self.content_budget:
                logger.warning(
                    "Embedding content truncated %d -> %d chars for item %r; chunk "
                    "exceeds the safety bound.",
                    len(content),
                    self.content_budget,
                    title,
                )
                content = content[: self.content_budget]
            parts.append(content)
        return self.embed(" ".join(parts), priority=priority)


# Keep the old name as an alias so references to OllamaEmbedder in type
# annotations and isinstance checks continue to work during the transition.
OllamaEmbedder = InProcessEmbedder


def _has_direction(vec: list[float]) -> bool:
    """Whether *vec* can be ranked as stored: in 32 bits, all finite and one not zero.

    Read back from the stored form: a value too large for 32 bits is an infinity
    there, or cannot be packed at all (``OverflowError``, as on Python 3.14), and
    one too small is zero.
    """
    try:
        stored = struct.unpack(f"{len(vec)}f", floats_to_bytes(vec))
    except OverflowError:
        return False
    return all(math.isfinite(value) for value in stored) and any(stored)


def floats_to_bytes(vec: list[float]) -> bytes:
    """Serialize float list to compact binary for SQLite BLOB storage."""
    return struct.pack(f"{len(vec)}f", *vec)


def bytes_to_floats(data: bytes) -> list[float]:
    """Deserialize a stored embedding blob back to a float list.

    Tolerates both encodings and never raises on a corrupt/legacy row: a
    legacy JSON-encoded list is decoded first, then the compact binary form
    (struct-packed floats). A blob whose length is not a multiple of 4, or
    that is otherwise unparseable, yields ``[]`` rather than a ``struct.error``
    — so one bad row can't abort a whole dedup sweep. Mirrors the guards in
    ``knowledge/retrieval._bytes_to_floats``.
    """
    if not data:
        return []
    # Legacy JSON-encoded embedding takes precedence: if the blob is valid JSON
    # it IS a JSON embedding (real packed-float bytes are ~never valid JSON), so
    # decode it here and NEVER fall through to the binary path — otherwise a
    # rejected-but-valid JSON blob whose byte length happens to be a multiple of
    # 4 would be misread as packed floats. Return [] for any malformed JSON
    # (non-list, non-numeric/boolean elements, or values that overflow float())
    # so one bad row is skipped instead of aborting the dedup sweep.
    try:
        parsed = json.loads(data)
    except (TypeError, ValueError, UnicodeDecodeError):
        parsed = None
    else:
        if isinstance(parsed, list):
            try:
                if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in parsed):
                    return [float(x) for x in parsed]
            except (ValueError, OverflowError):
                pass
        return []
    # Not JSON: compact binary form (struct-packed floats). A byte length that is
    # not a multiple of 4 is corrupt and would raise struct.error, so it is rejected.
    if isinstance(data, (bytes, bytearray)) and len(data) % 4 == 0:
        try:
            n = len(data) // 4
            return list(struct.unpack(f"{n}f", data))
        except struct.error:
            pass
    return []


def embed_signature(model: str, dim: int, content_budget: int = _EMBED_CONTENT_BUDGET) -> str:
    """Signature over the embedding inputs a re-embed can actually change.

    Built ON TOP of :func:`~kiro_crew.embeddings.embedding_space_signature`
    rather than beside it: the vector-space half of this identity is that
    function's output verbatim, so the knowledge library and vector memory cannot
    disagree about whether two vectors are comparable. An independently assembled
    hash over the same fields is NOT equivalent, however carefully written — it is
    a second definition of "same vector space", and the next input added to one
    definition reaches only that consumer. What that costs is concrete: an input
    the KB's half omits leaves the KB serving vectors from a space it thinks it is
    still in, and neither the per-search dimension guard nor the sig-gated rebuild
    can see the difference.

    The call goes through the MODULE (``_embeddings.``) rather than a from-import
    so the dependency is observable: displacing
    ``kiro_crew.embeddings.embedding_space_signature`` moves this value too, which
    is what pins derivation rather than mere agreement.

    ``content_budget`` is folded on afterwards because it is the KB's own input
    and no concern of memory's: change it and the same item folds a different
    amount of chunk text, so re-embedding that item is what fixes it. Items
    whose stored ``embedding_sig`` differs from the current one are re-embedded
    by the sig-gated rebuild (manual trigger and watcher self-heal both use it).
    The literal ``inprocess`` token names the runtime that produced the vector.

    Does NOT cover edits to ``embed_for_item``'s assembly logic (field
    set / join separator) — a value hash can't see code. Ceiling: such a change
    needs a manual ``force`` rebuild. Upgrade path: add an ast-normalized source
    hash here if that logic starts churning.
    """
    raw = f"{_embeddings.embedding_space_signature(model, dim)}|inprocess|{content_budget}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def embedder_signature(embedder: InProcessEmbedder) -> str:
    """Current sig for an embedder. Single source of truth for callsites so the
    set of inputs (model + dim + budget) can't drift between them.

    Reads ``dim`` defensively, resolving a missing attribute to the bundled width
    — the same answer :attr:`InProcessEmbedder.dim` itself falls back to. The
    parameter is typed as that class but the callers are duck-typed: this runs on
    the ingest path inside ``_embed_item``, where an ``AttributeError`` is caught
    per chunk and turns the whole job's status to ``failed``, so an embedder-shaped
    object that embeds perfectly well would report a failed ingest and leave the
    items unembedded. Degrading to the bundled width instead keeps the signature
    comparable for every embedder that does declare one, and only an embedder that
    declares no width at all is described by the default.
    """
    dim = getattr(embedder, "dim", None)
    if not isinstance(dim, int) or dim <= 0:
        dim = _embeddings.bundled_embedding_dim()
    return embed_signature(embedder.model, dim, embedder.content_budget)


def _positive_or(value: object, default: float) -> float:
    """Return ``value`` when it is a positive number, else ``default``.

    Guards a config-sourced timeout/budget: a missing key (None), an explicit
    ``0`` sentinel, a negative value, or a non-numeric all fall back to the
    built-in default rather than passing a nonsensical value to the embedder
    (a negative budget mangles slicing and log output). ``bool`` is excluded
    so ``True``/``False`` can't masquerade as ``1``/``0``.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return value
    return default


def create_embedder_from_config(config: dict) -> InProcessEmbedder:
    """Create the knowledge embedder (embeddings are always-on).

    Reads the ``knowledge`` section of the document it is handed: the gateway
    passes the two embed settings of the config it loaded, so the loader's
    reading of each value is the one used. Every legacy ``embedding_provider`` value
    ("ollama", "none") is treated as enabled — matching the loader's
    ``_coerce_embedding_provider`` so knowledge and vector memory never
    split-brain on the same config file.
    """
    # The model identity is derived live from the active backend, so a
    # register_embedding_backend swap changes the embed signature and triggers
    # the sig-gated knowledge re-embed. A legacy Ollama-era ``embedding_model``
    # config key is deliberately IGNORED here: honoring it would pin the sig to
    # a name the in-process runtime doesn't serve (e.g. "nomic-embed-text"),
    # mislabeling vectors actually produced by the bundled model AND defeating
    # swap-triggered re-embeds.
    #
    # Knowledge-Library-specific embed tuning survives the in-process move:
    # fall back to the module defaults unless the config supplies a *positive*
    # number (missing key, 0 sentinel, negative, or non-numeric all resolve to
    # the built-in default).
    knowledge_cfg = config.get("knowledge") if isinstance(config, dict) else None
    if not isinstance(knowledge_cfg, dict):
        # A hand-edited non-object section is a state the loader degrades too.
        knowledge_cfg = {}
    timeout_secs = _positive_or(knowledge_cfg.get("embed_timeout_secs"), TIMEOUT)
    content_budget = int(
        _positive_or(knowledge_cfg.get("embed_content_budget"), _EMBED_CONTENT_BUDGET)
    )
    return InProcessEmbedder(timeout_secs=timeout_secs, content_budget=content_budget)
