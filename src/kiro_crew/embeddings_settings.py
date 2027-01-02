"""The embedding runtime's settings.

The model, runtime and download constants, the scheduling priorities with the
per-call work deadline (``EmbeddingWork``), and the ``memory`` config knobs that
set idle eviction, the inference thread counts and the bulk duty cycle.

:mod:`kiro_crew.embeddings` stays the import path and the patch surface for every
name here; that module's comment lists the owners.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Callable, Iterator

from kiro_crew.config.loader import read_config_text  # noqa: F401 - facade surface
from kiro_crew.config.loader import config_local_path, config_path, read_merged_config_files
from kiro_crew.cpu_affinity import affinity_cpu_count

logger = logging.getLogger("kiro_crew.embeddings")


@dataclass
class EmbeddingWork:
    """A caller's monotonic deadline and cancellation, carried into native jobs.

    Queued inference is cancellable. A running native call retains its executor
    worker and admission until completion because native inference cannot stop.
    ``phases`` stays empty unless the work's owner seeds it with a first step; then
    each step the work enters is appended with its start time (:func:`enter_work_phase`,
    :func:`work_phase`), so a recall that runs out of time can say where its time went.
    """

    deadline: float
    cancelled: threading.Event = field(default_factory=threading.Event)
    priority: int = 2
    phases: list[tuple[str, float]] = field(default_factory=list)
    #: Whether a row scan under this work stops once it expired (:func:`stop_if_abandoned`).
    #: Only an owner whose caller discards a late answer sets it: a thread cannot be
    #: cancelled, so without the stop an abandoned scan keeps its worker to the end.
    stop_scans: bool = False

    def expired(self) -> bool:
        return self.cancelled.is_set() or time.monotonic() >= self.deadline

    def phase_report(self) -> str:
        """``<current phase> (<phase> <seconds>s, ...)``, the time spent in each phase."""
        marks = list(self.phases)  # a copy: a worker thread may still be appending
        ends = [at for _, at in marks[1:]] + [time.monotonic()]
        spent = ", ".join(f"{name} {end - at:.2f}s" for (name, at), end in zip(marks, ends))
        return f"{marks[-1][0]} ({spent})"


embedding_work: ContextVar[EmbeddingWork | None] = ContextVar("embedding_work", default=None)


def enter_work_phase(phase: str) -> None:
    """Record that the caller's :class:`EmbeddingWork` entered *phase*, if it tracks phases."""
    work = embedding_work.get()
    if work is not None and work.phases:
        work.phases.append((phase, time.monotonic()))


class ScanAbandoned(Exception):
    """A row scan stopped because the work it served expired and nobody waits for it.

    Not a ``TimeoutError``: on 3.11+ that is an ``OSError``, which store-read handlers
    catch as an unreadable store. ``executors.run_with_recall_deadline``, the one owner
    that sets ``stop_scans``, turns it into its own timeout.
    """


#: A scan looks at its deadline once per this many rows: often enough to free its worker
#: within milliseconds of the deadline, rarely enough to cost nothing measurable.
SCAN_CHECK_ROWS = 256


def stop_if_abandoned(scanned: int) -> None:
    """Raise :class:`ScanAbandoned` when the caller's work stops scans and has expired.

    *scanned* is the row a scan is on; only every :data:`SCAN_CHECK_ROWS`-th row checks.
    """
    if scanned % SCAN_CHECK_ROWS:
        return
    work = embedding_work.get()
    if work is not None and work.stop_scans and work.expired():
        raise ScanAbandoned("the caller's deadline passed during the scan")


@contextmanager
def work_phase(phase: str) -> Iterator[None]:
    """Record *phase* for the block, then resume the phase it interrupted."""
    work = embedding_work.get()
    resumed = work.phases[-1][0] if work is not None and work.phases else None
    enter_work_phase(phase)
    try:
        yield
    finally:
        if resumed is not None:
            enter_work_phase(resumed)


class EmbeddingQueueBusy(RuntimeError):
    """The shared model's queue was full, so an embed was refused before it queued.

    The one refusal worth trying again soon: the model is there and working, only
    behind other callers. A missing, failed or switched model is another error.
    """


#: True in the context of an embed that the shared model refused for a full queue
#: (:class:`EmbeddingQueueBusy`). ``embed()`` still answers None for it, as for every
#: failure; a caller that may try again reads it in :func:`watch_queue_refusal`.
embed_queue_refused: ContextVar[bool] = ContextVar("embed_queue_refused", default=False)


@contextmanager
def watch_queue_refusal() -> Iterator[Callable[[], bool]]:
    """Yield a check: was an embed in this block refused because the queue was full?

    The embed runs on the caller's own thread, so the check reads what that embed set.
    """
    token = embed_queue_refused.set(False)
    try:
        yield embed_queue_refused.get
    finally:
        embed_queue_refused.reset(token)


_EMBED_WAIT_SECS = 30.0


# ── Model constants ──

_GGUF_FILENAME = "qwen3-embedding-0.6b.gguf"
# Anything smaller than this is a truncated/placeholder file, not model weights.
_GGUF_MIN_BYTES = 1_000_000
# Stable model identifier: names the vector space, feeds the knowledge
# library's embed_signature staleness detection. Changing the model (or dim)
# invalidates stored vectors → triggers a re-embed/reindex.
_MODEL_ID = "qwen3-embedding:0.6b"
# sha256 of the published Qwen3-Embedding-0.6B Q8_0 GGUF. The trust anchor for
# every download source. Bump in lockstep when the published model is updated.
_GGUF_SHA256 = "06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439"
_DEFAULT_DIM = 1024  # Qwen3-Embedding-0.6B output dimension
_MODELS_DIR_NAME = "models"
# Stand-in path for a REJECTED custom model. Never created, so it can never
# satisfy model_file_present() and the embedder can never load — which is the
# point: a rejected spec must not carry the real (possibly protected) path.
_REJECTED_MODEL_SENTINEL = ".rejected-custom-model.invalid"

# ── Runtime constants ──

# Qwen3-Embedding requires last-token pooling (LLAMA_POOLING_TYPE_LAST), and it
# stays the pooling of every model whose id names no other (see
# model_pooling_type): the bundled model, and a custom model recorded before its
# file's declared pooling was honoured. The value is always passed explicitly.
_POOLING_TYPE_LAST = 3
# llama.cpp's `enum llama_pooling_type` values for the poolings a model can ask for.
_POOLING_TYPES = {"mean": 1, "cls": 2, "last": _POOLING_TYPE_LAST}
# Architectures the vendored llama.cpp runs WITHOUT a KV cache (the `res =
# nullptr` cases of llama_model::create_memory in src/llama-model.cpp, plus the
# t5encoder encoder-only path). llama_decode() routes them through encode(),
# which aborts unless one physical micro-batch holds every input token, whatever
# the GGUF says about causality. Keep this list a verbatim mirror of that switch
# whenever the vendored runtime is bumped: test/test_encoder_architecture_mirror.py
# requires every name here to be spelled by every vendored libllama binary, so a
# removed or renamed architecture fails the test unless its name is the suffix
# of another listed name (`bert` inside `modern-bert`: GNU ld tail-merges the
# strings, so only the terminating NUL can be required and the longer name still
# satisfies the check), while an ADDED cache-less architecture is invisible to it
# and must be re-mirrored by hand (see the bump procedure in _vendor/README.md).
# Membership decides only the micro-batch shape (see _model_context_policy);
# pooling comes from the model's id (see model_pooling_type).
# Non-causal models that DO keep a KV cache (llama-embed, or any decoder family
# re-tagged bidirectional) are not named here: they declare
# `<architecture>.attention.causal = false` and _model_context_policy() reads
# that key directly.
_ENCODER_ARCHITECTURES = frozenset(
    {
        "bert",
        "dream",
        "eurobert",
        "gemma-embedding",
        "jina-bert-v2",
        "jina-bert-v3",
        "llada",
        "llada-moe",
        "modern-bert",
        "neo-bert",
        "nomic-bert",
        "nomic-bert-moe",
        "rnd1",
        "t5encoder",
        "wavtokenizer-dec",
    }
)
# Context window for the embedding pass. Episodic memories are capped at
# 2000 chars and knowledge chunks are bounded by the chunker (~512 tokens +
# overlap, ≈5.8k chars max), so 2048 tokens covers both. Kept deliberately
# small: KV-cache size scales linearly with n_ctx (~115KB/token for this
# model) and the embedder may load in more than one process (gateway +
# kirocrew-core MCP server — the GGUF weights themselves are mmap'd and
# physically shared, the KV buffers are not). The logical batch still covers
# the complete input for last-token pooling; llama.cpp may split that work into
# smaller physical micro-batches without changing the resulting vector. This is
# the ceiling: a model trained for fewer positions is sized to its own count
# instead (see _model_context_policy).
_N_CTX = 2048
# Physical decode micro-batch. Keeping this below the logical batch bounds the
# compute scratch arena and llama.cpp's per-token output buffer (one row per
# micro-batch token, 610,772 bytes each for the shipped model) without reducing
# the accepted context. On the shipped Qwen3 file and the vendored Linux CPU
# runtime, 128, 256, 512 and 2048 produce byte-identical vectors under
# last-token pooling. 256 holds 317 MiB less anonymous memory than 512 once a
# long input has run, at the same embed latency, and 128 halves the compute
# arena and the output buffer again: 83 MiB less than 256, at no more CPU time.
_N_UBATCH = 128
# Safety truncation (chars) before inference, sized under _N_CTX at a
# conservative ~4 chars/token so a clipped input always fits the context
# window. Only pathological un-chunked blobs exceed this; mirrors the
# knowledge embedder's content-budget backstop. An input that still exceeds
# the logical batch after clipping (dense CJK/code, or a model sized below
# _N_CTX) is cut to its first n_batch tokens by the vendored binding's
# create_embedding() -> embed(truncate=True) path.
_MAX_EMBED_CHARS = 6_000
_LLM_LOAD_RETRY_SECS = 300.0  # re-attempt a failed model load after this long
# How long close() waits for the inference thread to finish its current job and
# exit. Bounded so an unload never wedges a shutdown; the thread is a daemon, so
# a straggler cannot hold the interpreter open either.
_INFER_STOP_TIMEOUT_SECS = 30.0
# Idle eviction. The loaded model is the largest single cost of an idle gateway:
# the GGUF mapping (~600 MB resident) plus llama.cpp's context buffers (~400 MB),
# held for the process lifetime once anything embedded. After this many seconds
# with no embed the model is unloaded; the next embed loads it again. 0 keeps it
# resident forever. Overridable as memory.embedding_idle_evict_secs; the shipped
# value is "auto", which is this on a machine that is not small.
_DEFAULT_IDLE_EVICT_SECS = 3600.0
# A machine with this much physical memory or less is "small", and "auto" means
# _SMALL_HOST_IDLE_EVICT_SECS there. The loaded model holds about 1.5 GB of a
# gateway's resident memory, 9% of a 16 GiB machine and 18% of an 8 GiB one. 16 GiB
# exactly, because a 16 GB machine reports at most 16,384 MiB on every platform
# (macOS exactly that, Linux and Windows a little less) and the next common size
# reports over 30,000. See docs/request-for-change/rfc-small-machine-embedding-release.md.
_SMALL_HOST_MAX_MIB = 16 * 1024
# Ten minutes, the idle release the resident speech model uses (stt.idle_evict_secs).
# A person showing up loads the model back before their build needs it
# (embeddings_shared.warm_embedder_for_person), so the shorter timer costs a reload in
# the background, not a wait.
_SMALL_HOST_IDLE_EVICT_SECS = 600.0
# How many times a person's embed may stop one background text inside the model
# (``kiro_crew.embeddings_preempt``). A stopped text starts over, so without a
# bound a steady stream of people's embeds could keep a long text from ever
# finishing. After this many stops it runs to its end, as every text did before.
_MAX_BULK_PREEMPTS = 3
# Longest the evictor sleeps between checks, so a config change is seen promptly.
_EVICT_POLL_MAX_SECS = 60.0
# Seconds without an embed before a loaded model rests: its weight pages (about
# 600 MB) leave the process and the model stays loaded (kiro_crew.embeddings_rest).
# A person opening, typing in or sending to a chat maps them back before their turn
# asks for a vector (embeddings_shared.warm_embedder_for_person), and so does the
# next embed's own start.
_IDLE_REST_SECS = 120.0
# How long a caller that can wait (an interactive or normal embed, off the event
# loop) blocks for a load it triggered, instead of getting None and falling back
# to keyword search. Bounded again by the caller's own EmbeddingWork deadline.
_COLD_LOAD_WAIT_SECS = 30.0
# llama.cpp sizes its compute pools from the HOST CPU COUNT when the caller does
# not pass them: n_threads = cpu//2 and n_threads_batch = cpu (see the vendored
# llama.py). Embedding is prompt processing, so it runs on the BATCH pool — on a
# 16-core host EVERY embed, even an 8-character one, fanned out across all 16
# cores and measured ~4.5 cores sustained inside the gateway. A 0.6B model over
# short text does not need that, and oversubscribing the box makes the pool both
# suffer and cause contention. Pinned to the established four-thread default
# here, overridable via memory.embedding_threads.
_DEFAULT_EMBED_THREADS = 4
# A host with at least _LARGE_HOST_MIN_CORES usable CPUs defaults to
# _LARGE_HOST_EMBED_THREADS instead. Inference scales near-linearly from 4 to 8
# threads (2,400 chars on a 16-core Graviton3: 8.4 s -> 4.2 s), but an embed
# competes with the memory searches and agent turns running beside it: on a
# 32-CPU x86 host with embeds back to back, 8 threads raised the p95 of the
# memory searches they overlapped from 1.29 s to 2.07 s against 4, while 6 cut
# embed time 15% and left that p95 at 1.30 s. At 12 cores 6 leaves half free. _DEFAULT_EMBED_THREADS stays 4 because it is
# also the value every saved config.json carries (see _embed_threads).
_LARGE_HOST_MIN_CORES = 12
_LARGE_HOST_EMBED_THREADS = 6
# One shared model and worker serve every store within this queue budget.
_MAX_PENDING_EMBEDS = 8
_INTERACTIVE_QUEUE_RESERVE = 2
# Interactive jobs (a recall's question) wait in the queue up to this many, first
# come first served, and their caller's own deadline ends the wait. 32 is the
# recall waiter pool (recall_pool_v2._WAITERS), so each recall waiting on a busy
# model keeps its place instead of answering by words. A queued job holds one text
# and its caller's thread, which already waits for its answer. Other work still
# stops at _MAX_PENDING_EMBEDS - _INTERACTIVE_QUEUE_RESERVE.
_MAX_INTERACTIVE_PENDING_EMBEDS = 32
_MAX_EMBED_BATCH_TEXTS = 8
# Bulk corpus loops (the post-migration re-embed sweep above all) run for as long
# as the corpus takes: measured 429 ms/row at 4 threads on ~500-character rows,
# so a 3,000-row migrated memory is ~21 minutes at a SUSTAINED 3.7 cores. That is
# indistinguishable from a runaway process to the user — laptop fans spin up and
# stay up — even though every row is legitimate work.
#
# Nobody is waiting on that work. A row with a NULL embedding is still FTS5
# keyword-searchable the moment it lands; the sweep only adds SEMANTIC reach over
# memories the user imported from a previous install. So the sweep is optimized
# for staying invisible, not for finishing early, and the defaults below are
# deliberately slow: one thread at a 20% duty cycle is ~0.2 of a core, which no
# fan reacts to. On the measured host that is ~7 s/row, so a 3,000-row backlog
# takes hours — and that is fine. It is idempotent and resumes across restarts
# (an unfinished row stays NULL and the next boot picks it up), so a machine that
# is never on long enough to finish still converges over several sessions.
#
# Two independent dials for a deployment that wants it faster (a server, or a
# user who wants semantic search over old memories today):
#
#   * ``memory.embedding_bulk_threads`` — threads for BULK jobs only, so raising
#     it never slows a query the user is waiting on. 0 means "inherit
#     ``embedding_threads``".
#   * ``memory.embedding_bulk_duty`` — the fraction of wall time the loop may
#     spend computing. 1.0 runs flat out.
#
# Total CPU work is unchanged either way (measured 1.39–1.57 CPU-seconds per row
# across 1/2/4 threads); what changes is how thinly it is spread. Fans respond to
# sustained load, so spreading it is the whole point. The one cost of spreading
# is that the ~700MB model stays resident while the sweep runs, which is why the
# sweep still probes for pending rows BEFORE loading anything.
_DEFAULT_BULK_THREADS = 1
_DEFAULT_BULK_DUTY = 0.2
# Floor on the duty cycle. A typo of 0.001 would otherwise turn a multi-hour
# sweep into a multi-week one, which is indistinguishable from it never running.
_MIN_BULK_DUTY = 0.05
# Duty a big repair backlog may use while the host is idle (bulk_backlog_boost):
# it drains about 2.5x faster than the default and still idles half the time.
_BACKLOG_BULK_DUTY = 0.5
# The idle test the active boost asks before each paced row, or None.
_backlog_boost: "Callable[[], bool] | None" = None
# Cap on a single pace sleep. This exists ONLY so one pathological row (a
# 6,000-character blob whose inference takes seconds) cannot park the sweep for
# minutes; it must stay well ABOVE the delay an ordinary row produces at the
# default duty (~5.6s at 1.39s/row and 0.2), or it would quietly override the
# configured duty on EVERY row instead of catching the outlier it is named for.
_MAX_BULK_PACE_SLEEP = 30.0
# Only log an embed's queue wait at INFO once it is long enough for a waiting
# caller to notice; below this it stays DEBUG so ordinary memory writes do not
# emit a line each.
_EMBED_WAIT_LOG_MS = 250.0
# Scheduling classes for the shared inference queue. The whole process shares ONE
# model on ONE thread, so a bulk corpus sweep and a user's query compete for the
# same single slot: without ordering, a short interactive embed waits behind
# however much background work happens to be queued. Lower value wins.
PRIORITY_INTERACTIVE = 0  # a human is blocked on this (prompt build, search box)
PRIORITY_NORMAL = 1  # bounded explicit write (one lesson, one preference)
PRIORITY_BULK = 2  # corpus loops: backfill, migration, ingestion, consolidation
# Shutdown outranks everything so close() is not stuck behind a queued sweep.
_PRIORITY_SENTINEL = -1

# Embed roles. A document is embedded as given. A query is prefixed with the
# instruction below, the asymmetric form Qwen3-Embedding was trained with: on the
# session recall sets it lifts vector R@1 from 0.556 to 0.722. Only session
# search's meaning leg sends a query; every other caller, memory recall
# included, embeds bare, because its fixed cosine floors were set on bare
# vectors and the prefix lowers every query-to-answer cosine.
EMBED_ROLE_DOCUMENT = "document"
EMBED_ROLE_QUERY = "query"
SESSION_QUERY_INSTRUCTION = (
    "Instruct: Given a search query, retrieve relevant passages from past "
    "engineering conversations\nQuery: "
)


def query_priority() -> int:
    """A recall query's priority: its turn's (``embedding_work``, set by the prompt
    build), so a worker turn's recall queues behind a person's; interactive when no
    owner named one (a search box, or a work carrying only a deadline). With the
    runtime fabric off every query is interactive, as on main."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return PRIORITY_INTERACTIVE
    work = embedding_work.get()
    if work is not None and work.priority < PRIORITY_BULK:
        return work.priority
    return PRIORITY_INTERACTIVE


def _work_for_priority(priority: int) -> EmbeddingWork:
    """Only explicit deadlines expire bulk work waiting on the shared duty cycle."""
    return embedding_work.get() or EmbeddingWork(
        math.inf if priority >= PRIORITY_BULK else time.monotonic() + _EMBED_WAIT_SECS
    )


# ── Download constants ──

_DOWNLOAD_MAX_ATTEMPTS = 6  # background startup task (long backoff, may span hours)
DOWNLOAD_ATTEMPTS_INTERACTIVE = 3  # dashboard Enable/Retry click (fast feedback)
_DOWNLOAD_BACKOFF_BASE_SECS = 60.0
_DOWNLOAD_BACKOFF_CAP_SECS = 1800.0
# Escape hatch for tests/CI: never kick a 610MB model download from a test run.
_SKIP_DOWNLOAD_ENV = "KIROCREW_SKIP_MODEL_DOWNLOAD"
# Distribution: public CloudFront CDN in front of Kiro Crew's OWN model bucket
# (kirocrew-models, reachable only through the distribution's OAC — the bucket
# itself blocks public access). Serving our own copy rather than sharing another
# project's bucket keeps the download signal attributable: a fetch here is a
# Kiro Crew first-install, uncontaminated by another product's traffic.
# Plain HTTPS, no git access and no cloud SDK required. The
# sha256 pin above is the trust anchor for every source, so a tampered CDN
# object can only fail verification. Resolution order: KIROCREW_EMBED_MODEL_URL
# env, then the memory.embed_model_url config knob, then this default. The URL
# basename (qwen3-embedding-0.6b.gguf) intentionally differs from the on-disk
# _GGUF_FILENAME — the sha pin, not the name, is the integrity gate.
_MODEL_URL_ENV = "KIROCREW_EMBED_MODEL_URL"
# Custom-model escape hatch: an absolute path to a user-supplied GGUF. When set
# (env, or the memory.embed_model_path config knob) Kiro Crew runs THAT model and
# never downloads or installs the bundled default — including when the default's
# pinned version changes. No sha256 pin is applied: the pin is the trust anchor
# for a NETWORK download, whereas a local file is trusted by provenance (the
# user put it there). Note a GGUF is parsed by native llama.cpp code, so this
# knob is deliberately config-file-only — it is NOT in the dashboard's
# _EDITABLE_CONFIG allowlist, so no API caller and no agent can point the
# embedder at an arbitrary file.
_MODEL_PATH_ENV = "KIROCREW_EMBED_MODEL_PATH"
_DEFAULT_MODEL_URL = "https://d3j0sthz5doyui.cloudfront.net/models/qwen3-embedding-0.6b.gguf"
_HTTP_TIMEOUT_SECS = 1800  # 610MB at >=340KB/s; slower links retry with backoff
_HTTP_CHUNK_BYTES = 1 << 20
# Reported by the shared transfer engine every ~16MB so the status endpoint can
# report byte-level progress; the dashboard renders a determinate progress bar
# from it.
_PROGRESS_EVERY_BYTES = 16 << 20


def _read_memory_config() -> dict:
    """Read the raw ``memory`` section, ``config.local.json`` over ``config.json``. Never raises.

    Read raw rather than through the config loader so the download thread and
    the backend factory never depend on the config dataclass import graph
    (which imports large parts of the package). The overlay's keys win, as they
    do for the loader: a knob set only in ``config.local.json`` is the one the
    loader and Settings report, so it must be the one the embedder runs with.
    A file that is absent or unreadable contributes nothing.
    """
    section = read_merged_config_files(config_path(), config_local_path()).get("memory", {})
    return section if isinstance(section, dict) else {}


def embedding_idle_evict_secs() -> float:
    """Seconds without an embed before the model is unloaded; 0 means never.

    Raw ``memory`` section, like the thread counts: read by the evictor thread,
    which must not pull in the config dataclass graph. A stored number of seconds
    (``0`` and ``3600`` included) is the operator's and is returned as it is. The
    shipped value ``"auto"``, a missing value and anything else that is not a
    non-negative number pick by machine size: :data:`_SMALL_HOST_IDLE_EVICT_SECS`
    on a :func:`small_memory_host`, :data:`_DEFAULT_IDLE_EVICT_SECS` elsewhere.
    """
    raw = _read_memory_config().get("embedding_idle_evict_secs")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw >= 0:
        return float(raw)
    return _SMALL_HOST_IDLE_EVICT_SECS if small_memory_host() else _DEFAULT_IDLE_EVICT_SECS


_small_host_cache: "list[bool]" = []


def small_memory_host() -> bool:
    """Whether this machine has :data:`_SMALL_HOST_MAX_MIB` of physical memory or less.

    Read once per process through ``platform_compat.host_total_mib`` (``sysconf``
    on Linux and macOS, ``GlobalMemoryStatusEx`` on Windows): physical memory does
    not change under a running process. A machine whose memory cannot be read is
    not small, so it keeps the behaviour it had before this rule.
    """
    if not _small_host_cache:
        from kiro_crew.platform_compat import host_total_mib

        try:
            total = host_total_mib()
        except Exception:  # noqa: BLE001 - an unread size keeps the larger-machine default
            total = 0
        _small_host_cache.append(0 < total <= _SMALL_HOST_MAX_MIB)
    return _small_host_cache[0]


def embedding_weight_repack() -> bool:
    """Whether llama.cpp keeps its CPU-repacked copy of the embedding weights.

    Raw ``memory`` section, read once per model load. Only an explicit ``false``
    turns repacking off; anything else keeps llama.cpp's default (on), so vectors
    stay what they were unless the operator opts out.
    """
    return _read_memory_config().get("embedding_weight_repack") is not False


def _embed_threads() -> int:
    """Thread count for llama.cpp's embedding compute pools.

    Read from the RAW ``memory`` config section for the same reason the rest of
    this module does: the download thread and the backend factory must not pull
    in the full config dataclass import graph.

    The count comes from :func:`kiro_crew.cpu_affinity.affinity_cpu_count`, not
    ``os.cpu_count``: under a CPU-set restriction (``--cpuset-cpus``, ``taskset``)
    the latter reports the host's cores, so the cap below would compute from 64 on
    a 2-core allowance and answer four threads where two is the whole allowance.
    The default policy below also caps that count by a cgroup ``cpu.max`` quota
    (:func:`kiro_crew.session_start_sizing.quota_capped_cpus`), which sets no
    mask: a 2-CPU ``docker --cpus`` limit on a 64-core host defaults to one thread.

    An operator value OTHER than the declared :data:`_DEFAULT_EMBED_THREADS` is
    honoured up to that count. Default policy caps the default one core BELOW it
    instead, so a 2-vCPU host keeps a core for the event loop rather than handing
    llama.cpp the whole box. It is a ceiling on the default, not a replacement
    for it. A process that may use :data:`_LARGE_HOST_MIN_CORES` or more CPUs
    defaults to :data:`_LARGE_HOST_EMBED_THREADS` instead: a 16-core host
    answers 6, an 8-core laptop 4.

    A raw value EQUAL to the default is default policy, not operator intent.
    ``MemoryConfig.embedding_threads`` is a dataclass field defaulting to 4 and
    ``KiroCrewConfig.save()`` publishes every field, so a fresh install's
    ``config.json`` carries a 4 nobody typed; reading that as a choice would
    hand the whole box to exactly the hosts this cap protects. The cost is that
    4 cannot be pinned where the process may use 4 or fewer CPUs, or
    :data:`_LARGE_HOST_MIN_CORES` or more (there it runs
    :data:`_LARGE_HOST_EMBED_THREADS`) -- any other number can.
    """
    from kiro_crew.session_start_sizing import quota_capped_cpus

    raw = _read_memory_config().get("embedding_threads")
    cores = affinity_cpu_count()
    requested = raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0
    if requested and requested != _DEFAULT_EMBED_THREADS:
        return max(1, min(requested, cores or _DEFAULT_EMBED_THREADS))
    cores = quota_capped_cpus(cores)
    if cores is None:
        return _DEFAULT_EMBED_THREADS
    if cores >= _LARGE_HOST_MIN_CORES:
        return _LARGE_HOST_EMBED_THREADS
    return max(1, min(_DEFAULT_EMBED_THREADS, cores - 1))


def bulk_embed_threads() -> int:
    """Thread count for ``PRIORITY_BULK`` inference, from ``memory``.

    Defaults to :data:`_DEFAULT_BULK_THREADS` — one thread, because nothing is
    waiting on bulk work and a single thread is what keeps it off the fans. An
    explicit 0 means "inherit :func:`_embed_threads`", which is how a deployment
    opts back into the interactive pool for its sweeps. A value above the
    interactive count is honoured but still clamped to the CPUs this process
    may run on, the same count :func:`_embed_threads` reads.
    """
    raw = _read_memory_config().get("embedding_bulk_threads")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raw = _DEFAULT_BULK_THREADS
    elif raw == 0:
        return _embed_threads()
    return max(1, min(raw, affinity_cpu_count() or _DEFAULT_EMBED_THREADS))


def bulk_duty_cycle() -> float:
    """Fraction of wall time a bulk corpus loop targets for inference.

    A target rather than a ceiling: :func:`bulk_pace_delay` caps one pause at
    :data:`_MAX_BULK_PACE_SLEEP`, so a row slow enough to ask for more idle than
    that runs at a higher effective duty than configured.

    1.0 disables pacing (the pre-existing behaviour). Anything else is clamped to
    ``[_MIN_BULK_DUTY, 1.0]``, so a typo cannot stretch a sweep to the point
    where it looks stalled. Bools are rejected before ``isinstance(x, int)`` can
    accept ``True`` as 1.

    Non-finite values are rejected explicitly rather than left to the clamp. This
    reads the RAW config section — the loader's ``_safe_float`` guard is NOT in
    the path — and ``json.load`` accepts the ``NaN`` literal, which compares
    false against every bound and would slip through ``max()`` unchanged.

    ``float()`` itself can raise: ``json.load`` yields arbitrary-precision ints,
    and one wider than a double (a 309-digit integer) raises ``OverflowError``.
    That would propagate out through ``bulk_pace_delay`` into the sweep and abort
    it, leaving every pending row NULL — a config typo must degrade to the
    default, never stop the sweep.
    """
    raw = _read_memory_config().get("embedding_bulk_duty")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raw = _DEFAULT_BULK_DUTY
    try:
        duty = float(raw)
    except (OverflowError, ValueError):
        duty = _DEFAULT_BULK_DUTY
    if not math.isfinite(duty):
        duty = _DEFAULT_BULK_DUTY
    if duty >= 1.0:
        return 1.0
    # Only the shipped duty is raised; any other value the operator chose is kept.
    # A config that spells out 0.2 reads the same as the default and is boosted.
    if duty == _DEFAULT_BULK_DUTY and _backlog_boost_allowed():
        return _BACKLOG_BULK_DUTY
    return max(_MIN_BULK_DUTY, duty)


def _backlog_boost_allowed() -> bool:
    allowed = _backlog_boost
    if allowed is None:
        return False
    try:
        return bool(allowed())
    except Exception:  # noqa: BLE001 - an idle probe that fails reads as busy
        logger.debug("Backlog boost idle probe failed; keeping the default duty", exc_info=True)
        return False


@contextmanager
def bulk_backlog_boost(allowed: "Callable[[], bool]") -> Iterator[None]:
    """Pace bulk work at :data:`_BACKLOG_BULK_DUTY` inside this block while *allowed*.

    For a repair visit that found a big backlog. *allowed* is asked again on every
    paced row (the sweep's own pause and the inference worker's pause between bulk
    jobs), so the duty falls back to the default the moment the host gets busy.
    Process-wide while active, so other bulk work paces the same way meanwhile.
    """
    global _backlog_boost
    _backlog_boost = allowed
    try:
        yield
    finally:
        _backlog_boost = None


def bulk_pace_delay(elapsed: float) -> float:
    """Seconds a bulk loop should idle after a unit of work taking *elapsed*.

    Duty *d* means work occupies ``d`` of the cycle, so the idle share is
    ``elapsed * (1 - d) / d`` — at ``d = 0.5`` the loop sleeps for exactly as
    long as it worked. Returns 0.0 when pacing is off, and never returns more
    than :data:`_MAX_BULK_PACE_SLEEP`.

    Corpus callers sleep without a model lock. The shared inference worker also
    applies this delay between bulk jobs, with an interruptible wait so an
    interactive query can wake it immediately. Independent stores therefore
    share one duty cycle rather than keeping the worker busy during each other's
    pauses.
    """
    if elapsed <= 0:
        return 0.0
    duty = bulk_duty_cycle()
    if duty >= 1.0:
        return 0.0
    return min(elapsed * (1.0 - duty) / duty, _MAX_BULK_PACE_SLEEP)


# ── Child-process inference ──

# Niceness the inference child runs at. The child serves interactive and bulk
# work alike, so it is lowered once for the whole process: on a busy host the
# gateway's event loop wins the CPU, and a query that loses too much time to it
# reaches its own deadline and degrades to keyword search as it does today.
_CHILD_NICE = 10
# A request the child is working on that stays unanswered past this budget
# (base plus a share per text, so a full 8-text bulk batch on one niced thread
# fits) means a wedged runtime: the child is killed and respawned. It is checked
# for every outstanding request, including ones whose caller already gave up at
# its own deadline (30 s for interactive work), so interactive-only traffic still
# recovers a wedged child.
_CHILD_CALL_BASE_SECS = 60.0
_CHILD_CALL_SECS_PER_TEXT = 30.0
# How long the loader waits for a fresh child to load the model and say ready.
_CHILD_LOAD_TIMEOUT_SECS = 300.0
# Respawn backoff after the child dies: 1, 2, 4, ... seconds, capped.
_CHILD_RESPAWN_BASE_SECS = 1.0
_CHILD_RESPAWN_CAP_SECS = 300.0
# A child must stay up this long before an answered embed resets the backoff, so
# text that crashes the runtime cannot hold the respawn delay at its minimum.
_CHILD_STABLE_SECS = 60.0


def embedding_child_process_enabled() -> bool:
    """Whether model load and inference run in a child process (``memory``).

    ``memory.embedding_child_process``, default off: the model runs in-process on
    the inference thread exactly as before. ``true`` moves it to a child. Read
    raw like the other knobs here; anything but a literal ``true`` keeps the
    default. Read at each model load, so the switch takes effect at the next
    load (gateway restart, or the next load after an idle unload).
    """
    return _read_memory_config().get("embedding_child_process") is True
