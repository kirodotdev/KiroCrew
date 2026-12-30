"""Ingestion pipeline -- orchestrates read -> chunk -> extract -> store."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import importlib as _importlib
import json
import logging
import os
import sys as _sys
import time as _time
import weakref
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar
from uuid import uuid4

from kiro_crew import _facade_mirror, _sqlite_compat
from kiro_crew.embeddings import PRIORITY_NORMAL
from kiro_crew.llm_helpers import _extract_json_of_type
from kiro_crew.security import (  # noqa: F401 - pinned by test_ingestion_facade.py
    is_sensitive_path,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.sel import sel

from .audience import document_readers, entity_readable_by_all, may_share_holder
from .chunker import CHUNK_OVERLAP, CHUNK_TOKEN_SIZE, HeadingAwareChunker
from .dedup import PERSISTENT_SOURCE_TYPES, dedup_document
from .embedder import embedder_signature, floats_to_bytes
from .entity_resolution import resolve_entity, resolve_or_add_entity, sqlite_text
from .extractor import EntityExtractor, _is_harness_refusal, extraction_failed, extraction_source
from .ingestion_budget import ImportChunkBudget, _import_chunk_budget
from .ingestion_jobs import record_failed_extractions
from .partial_index import mark_partial
from .readers import FileReader
from .store import AUTO_ADDED_PROP, MAX_ENTITY_ALIAS_LEN, MAX_ENTITY_ALIASES, KnowledgeStore

#: Per-task depth of :meth:`IngestionPipeline.ingestion_in_flight` holds, so a
#: nested entry by a current holder is a no-op instead of a second acquisition.
_INGESTION_GATE_DEPTH: contextvars.ContextVar[int] = contextvars.ContextVar(
    "kirocrew_ingestion_gate_depth", default=0
)
#: Set in a context handed to a task by a current gate holder: the task's first
#: hold joins the holder's admission instead of waiting behind a maintenance
#: window that began waiting in between (see IngestionGate.ingestion_in_flight).
_INGESTION_GATE_ADMITTED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "kirocrew_ingestion_gate_admitted", default=False
)


def handoff_gate_context() -> contextvars.Context:
    """The context for a background task started by a current gate holder.

    ``asyncio.create_task`` copies the creating task's context, so a task
    created inside an ``IngestionPipeline.ingestion_in_flight()`` hold would
    inherit the depth and treat its own entry as nested -- running its ingest
    without the gate once the creator releases. This copy resets the depth so
    the task takes a real hold of its own, and marks it admitted so that first
    hold cannot block behind a maintenance window the holder is keeping open:
    the holder waits for the task's hold, the window waits for the holder, and
    the task waiting for the window would close the cycle until the window's
    timeout. A first hold taken once no hold is open waits for the window like
    any other (``IngestionGate.ingestion_in_flight``).
    """
    ctx = contextvars.copy_context()
    ctx.run(_INGESTION_GATE_DEPTH.set, 0)
    ctx.run(_INGESTION_GATE_ADMITTED.set, True)
    return ctx


logger = logging.getLogger(__name__)

#: Extensions routed to the code-aware chunker. Must be a subset of
#: ``FileReader.SUPPORTED`` -- that set is the folder-scan gate, so an extension
#: listed here but absent there never reaches this dispatch at all.
CODE_EXTS = {
    '.py', '.java', '.ts', '.js', '.rs', '.go', '.rb', '.c', '.cpp', '.h',
    '.sh', '.ps1', '.psm1', '.php', '.cs', '.kt', '.kts', '.swift', '.scala',
}

MARKDOWN_EXTS = {'.md', '.docx'}

#: ``ingestion_jobs.status`` for a write the pre-ingest gate refused because the
#: exact content is already in the Library. Terminal, like 'completed'.
DUPLICATE_JOB_STATUS = 'skipped_duplicate'

DEFAULT_MAX_INGEST_FILE_MB = 100.0
_MB = 1024 * 1024

# ---------------------------------------------------------------------------
# Embed rate limiter — token bucket (items/min) applied globally.
# ---------------------------------------------------------------------------


class EmbedRateLimiter:
    """Token-bucket rate limiter for embedding generation (items/min).

    Thread-safe via asyncio.Lock (all callers are on the event loop).
    ``rate_limit=0`` disables the limiter (unbounded).
    """

    def __init__(self, rate_limit: int = 0):
        self._rate_limit = rate_limit
        self._tokens: float = float(rate_limit) if rate_limit else 0.0
        self._last_refill: float = _time.monotonic()
        self._lock = asyncio.Lock()

    @property
    def rate_limit(self) -> int:
        return self._rate_limit

    @rate_limit.setter
    def rate_limit(self, value: int) -> None:
        self._rate_limit = max(0, value)
        # Reset bucket on config change.
        self._tokens = float(self._rate_limit)
        self._last_refill = _time.monotonic()

    async def acquire(self) -> None:
        """Wait until a token is available. No-op when rate_limit is 0."""
        while True:
            async with self._lock:
                if self._rate_limit <= 0:
                    return
                now = _time.monotonic()
                elapsed = now - self._last_refill
                # Refill at rate_limit tokens per 60 seconds.
                refill = elapsed * (self._rate_limit / 60.0)
                self._tokens = min(float(self._rate_limit), self._tokens + refill)
                self._last_refill = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait_secs = (1.0 - self._tokens) / (self._rate_limit / 60.0)
            # No token yet: wait for one to accrue, then take it under the lock
            # like any other caller. Waiters that slept together each go back
            # for their own token, so one refill admits one of them, not all.
            await asyncio.sleep(max(0.01, wait_secs))


# Singleton rate limiter — initialized from config on first use.
_embed_rate_limiter: EmbedRateLimiter | None = None


def get_embed_rate_limiter() -> EmbedRateLimiter:
    """Get or create the global embed rate limiter (reads config live)."""
    global _embed_rate_limiter
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        rate = max(0, int(KiroCrewConfig.load().knowledge.embed_rate_limit))
    except Exception:
        rate = 0
    if _embed_rate_limiter is None:
        _embed_rate_limiter = EmbedRateLimiter(rate)
    elif _embed_rate_limiter.rate_limit != rate:
        _embed_rate_limiter.rate_limit = rate
    return _embed_rate_limiter


_T = TypeVar("_T")


async def run_to_completion(fn: Callable[[], _T]) -> _T:
    """Run ``fn`` on a worker thread, guaranteed to run even if cancelled.

    A bare ``await asyncio.to_thread(fn)`` can drop ``fn`` entirely: when
    cancellation arrives while the work item is still QUEUED in the executor,
    the wrapped future is cancelled before ``fn`` ever starts. The ingestion
    finalizers pair a committed delete with its state finalization, so a
    skipped finalizer strands committed data (the next scan re-ingests
    alongside it -> duplicates). Shield the worker task; on cancellation,
    wait for it to finish, then re-raise.

    ``fn``'s return value is forwarded, so a unit that both mutates and
    reports a result (a duplicate skip returning its job id) travels as one
    hop instead of splitting the mutation from the value across an await.
    Cancellation still wins: the work is drained, but the value is dropped.
    """
    task = asyncio.ensure_future(asyncio.to_thread(fn))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # The finalizer is bounded sync DB work: drain it even under repeated
        # cancellation, then let the cancellation proceed.
        while not task.done():
            try:
                await asyncio.wait([task])
            except asyncio.CancelledError:
                continue
        exc = task.exception()
        if exc is not None:
            # Retrieve + surface the failure; the CancelledError still wins.
            logger.error("Finalizer failed during cancellation: %s", exc)
        raise


class FileTooLargeError(RuntimeError):
    """Raised when a source file exceeds ``knowledge.max_ingest_file_mb``."""


def _max_ingest_file_mb() -> float:
    # config.loader imports knowledge.doc_links, so a top-level import here
    # would create an import cycle.
    from kiro_crew.config.loader import KiroCrewConfig  # circular import
    try:
        return KiroCrewConfig.load().knowledge.max_ingest_file_mb
    except Exception:
        return DEFAULT_MAX_INGEST_FILE_MB


def _run_chunker(chunker: HeadingAwareChunker, ext: str, text: str, uri: str) -> list[dict]:
    """Dispatch to the right chunker. CPU-bound -- run via asyncio.to_thread."""
    if ext == '.pptx':
        return chunker.chunk_slides(text)
    if ext in CODE_EXTS:
        return chunker.chunk_code(text, language=ext.lstrip('.'))
    if ext in MARKDOWN_EXTS:
        return chunker.chunk_markdown(text)
    return chunker.chunk(text, source_uri=uri)


def _redact(text: str | None) -> str | None:
    """Redact LLM-derived text before storing."""
    if not text:
        return text
    from kiro_crew.security import redact
    text = redact(text)
    return text


def _redact_for_ingest(text: str) -> str:
    """Scrub a document's OWN text of secrets before anything downstream reads it.

    Distinct from :func:`_redact`, which cleans text the model produced. This one
    runs on the raw document, ahead of chunking, extraction and storage, so a
    credential pasted into a file never reaches the extraction worker or the index.
    Same helper the artifact path uses on its body.
    """
    from kiro_crew.security import redact
    cleaned = redact(text)
    return cleaned


def _coerce_chunk_param(value: object, default: int, minimum: int) -> int:
    """Coerce a per-source chunk_size/chunk_overlap property to a usable int.

    Source ``properties`` are user-editable JSON (the dashboard add_source API
    accepts an arbitrary ``properties`` object), so these may hold a
    non-numeric string ("abc", "1.5"), NaN, or a nonsensical number. int()
    raises ValueError/TypeError on those — and by the time the chunker is
    built the ingestion job row already exists, so the crash aborts the ingest
    and strands the job in 'processing'. Fall back to the default instead, and
    treat values below ``minimum`` (e.g. a zero/negative target_size, which
    breaks the recursive splitter) as absent.
    """
    try:
        coerced = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return default
    return coerced if coerced >= minimum else default


def _job_status(processed: int, total: int) -> str:
    if processed == 0 and total > 0:
        return 'failed'
    if processed < total:
        return 'partial'
    return 'completed'


def _coerce_aliases(
    raw: object, exclude: str, *, limit: int = MAX_ENTITY_ALIASES
) -> list[str] | None:
    """Sanitize and bound a raw aliases value from LLM extraction output.

    Returns a non-empty list of redacted alias strings, or ``None`` when the
    result would be empty (so the caller can pass ``aliases=None`` to
    ``add_entity`` and leave the column as its ``DEFAULT '[]'``).

    ``exclude`` is the entity's canonical name: the name itself is never
    stored as its own alias, but the check is a safety net — with bare
    canonicals the name should not appear in the list anyway.

    Cap is applied to the count of VALID accepted aliases, NOT to the raw
    input position.  A raw list like ``[None, None, ..., None, "Music Bank"]``
    with 11 elements correctly keeps ``"Music Bank"`` rather than discarding it
    because invalid entries consumed the first 10 slots.

    Identity resolution probes one extra valid alias to detect an incomplete
    evidence set; persisted aliases still use ``MAX_ENTITY_ALIASES``.
    """
    if not isinstance(raw, list):
        return None

    accepted: list[str] = []
    accepted_cf: set[str] = set()
    exclude_cf = exclude.casefold()
    overflow = 0

    for a in raw:
        if not isinstance(a, str):
            continue
        stripped = a.strip()
        if not stripped:
            continue
        # Redact the FULL stripped alias before truncating: a credential URL
        # cut mid-token (e.g. before the terminating `@host`) would defeat
        # redaction if truncation preceded it.
        redacted = _redact(stripped)
        if not redacted:
            continue
        truncated = redacted[:MAX_ENTITY_ALIAS_LEN]
        if not truncated:
            continue
        # A lone surrogate (from a JSON "\ud800" escape in the model output)
        # cannot be bound by SQLite for identity lookup or storage.
        try:
            truncated.encode("utf-8")
        except UnicodeEncodeError:
            continue
        cf = truncated.casefold()
        # Reject if casefold-equivalent to entity's canonical name.
        if cf == exclude_cf:
            continue
        # Casefold dedupe within this call.
        if cf in accepted_cf:
            continue
        if len(accepted) >= limit:
            overflow += 1
            continue
        accepted.append(truncated)
        accepted_cf.add(cf)

    if overflow > 0:
        logger.warning(
            "_coerce_aliases: %d alias(es) discarded (limit %d) for entity %r",
            overflow,
            limit,
            exclude,
        )
    return accepted or None


def _first_line_title(content: str) -> str:
    """Extract title from first non-empty line, stripped of markdown markers."""
    for line in content.split("\n"):
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:80]
    return ""


_SUMMARY_PAYLOAD_KEYS = frozenset({"topic", "themes"})


def _summary_shaped(value: object) -> bool:
    """Prefer predicate: a dict carrying at least one source-summary field.

    Disambiguates the payload from stray braced JSON in the surrounding prose
    or in the untrusted section summaries echoed back by the model -- those
    parse as dicts but never carry the ``topic``/``themes`` fields this
    caller consumes."""
    return isinstance(value, dict) and not _SUMMARY_PAYLOAD_KEYS.isdisjoint(value)


def _doc_holders_by_content_hash(
    store: KnowledgeStore, content_hash: str, exclude_source_id: str | None = None
) -> list[dict]:
    """Every source holding this exact content, first-written first.

    The rows ``find_doc_by_content_hash`` picks its first from, one per source,
    so the duplicate gate can pass over a holder it may not join (another
    audience's copy) and reach the next one.
    """
    sql = (
        "SELECT i.source_id, s.source_type, s.name AS source_name "
        "FROM items i JOIN sources s ON s.id = i.source_id "
        "WHERE i.content_hash = ?"
    )
    params: list[str] = [content_hash]
    if exclude_source_id:
        sql += " AND i.source_id != ?"
        params.append(exclude_source_id)
    sql += " GROUP BY i.source_id ORDER BY MIN(i.rowid)"
    return [dict(r) for r in store.db.execute(sql, tuple(params)).fetchall()]


class IngestionPipeline:
    """Orchestrates: read file -> chunk -> extract entities -> store."""

    def __init__(self, store: KnowledgeStore, extractor: EntityExtractor,
                 chunker: HeadingAwareChunker, reader: FileReader, embedder=None,
                 dedup_enabled: bool = True):
        self.store = store
        self.extractor = extractor
        self.chunker = chunker
        self.reader = reader
        self.embedder = embedder
        self._dedup_enabled = dedup_enabled
        # Cross-file cost ceiling for the EXPLICIT import paths (single-file add,
        # agent add, direct text ingest, remote sync). The watcher path has its
        # own per-sweep budgets; this bounds the windowless explicit path. One
        # instance per pipeline (per gateway process), so a run of successive
        # explicit adds shares one rolling window. Budget is refreshed from live
        # config on each ingest, so it is 0/unbounded by default and a config
        # change takes effect without a restart.
        self._import_budget = ImportChunkBudget()
        # One lock per source whose whole item group an ingest replaces. The group is
        # read before the extraction and deleted after it, so two overlapping ingests
        # of one source would each miss the other's items and store the text twice.
        self._source_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )

    async def reserve_import_budget(self) -> int | None:
        """Reserve explicit-import admission BEFORE the caller accepts the work.

        For a route that answers the client and ingests afterwards, discovering a
        refusal inside the background task is too late: the multipart upload route
        replies 'processing', and the staged temp file is the only server-side copy
        (its ``finally`` unlinks it), so a refusal found later discards a file the
        client was told had been accepted. Reserving here puts the refusal at the
        response -- 429, matching what ``ingest_text`` already answers -- and the
        token is handed to :meth:`ingest_file`, which then owns settling or
        releasing it, so admission cannot be lost in between.

        Raises :class:`ImportChunkBudgetError` when the window is exhausted.
        Returns ``None`` when the budget is disabled -- which is an ADMISSION, not
        an absent one -- so hand the result over as-is together with
        ``count_toward_import_budget=False``, and let that flag be what tells
        :meth:`ingest_file` not to enter the budget a second time.
        """
        return await self._enter_import_budget(True)

    def _whole_source(
        self, source_id: str, old_item_ids: list[str] | None
    ) -> AbstractAsyncContextManager[None]:
        """The source's lock for an ingest that replaces its whole item group."""
        if not source_id or old_item_ids is not None:
            return nullcontext()
        return self._source_locks.setdefault(source_id, asyncio.Lock())

    def release_import_budget(self, token: int | None) -> None:
        """Reclaim a token from :meth:`reserve_import_budget` that never reached
        :meth:`ingest_file` -- the caller failed between reserving and handing it
        over. A no-op for ``None``. Once handed over, ingest_file's own finally
        owns it and calling this as well would be the double-release that
        :meth:`ImportChunkBudget.release` is written to tolerate.
        """
        self._import_budget.release(token)

    async def _enter_import_budget(self, count_toward_import_budget: bool) -> int | None:
        """Refresh the explicit-import budget from live config and RESERVE against
        the rolling window, refusing the call if the window is already exhausted.

        Returns a reservation token to settle/release on the way out, or ``None``
        when the budget is disabled or this is a non-explicit caller. The
        automated paths -- both folder-watcher sweeps and artifact sync -- pass
        ``count_toward_import_budget=False`` because they are already governed by
        their own budgets; for them this is a no-op that returns ``None``.
        Raises :class:`ImportChunkBudgetError` when an explicit call is refused.

        The config read is offloaded: ``_import_chunk_budget`` does a synchronous
        ``KiroCrewConfig.load()`` (stat + read + parse of config.json), which must
        not run on the event loop.
        """
        if not count_toward_import_budget:
            return None
        self._import_budget.set_budget(await asyncio.to_thread(_import_chunk_budget))
        return self._import_budget.reserve()

    def _resolve_old_item_ids(self, source_id: str | None) -> list[str]:
        """The source's full pre-existing item group: the ids a replace-all
        ingest supersedes and must delete.

        Materializes one row per item in the source -- tens of thousands on a
        large library, over a second of blocking SQLite -- so callers MUST run
        it on a worker thread (``store.db`` is thread-local), never on the
        event loop. The ingest paths fold it into the duplicate-gate hop, just
        ahead of the gate's own transaction.
        """
        return [row['id'] for row in self.store.db.execute(
            "SELECT id FROM items WHERE source_id = ?", (source_id,)).fetchall()]

    def _skip_as_duplicate(self, content_hash: str, source_id: str | None,
                           old_item_ids: list[str] | None = None,
                           on_duplicate: Callable[[str], None] | None = None,
                           read_stamps: dict[str, str] | None = None) -> str | None:
        """Terminal job id when this exact document is already in the Library.

        Returns ``None`` when the write should proceed.

        Every chunk of a document carries the document's whole-text
        ``content_hash``, so an exact hit on that indexed column means the text is
        already stored. Refusing the write here -- rather than writing it and
        letting the de-duplication sweep collapse it afterwards -- is what makes
        "no duplicate is written" true, and it costs one indexed lookup instead of
        a chunking pass plus an LLM extraction call per chunk. It covers every
        ingest path because it sits inside the pipeline, not at a call site.

        A hit inside *source_id* itself is not a duplicate: that is the same
        document being re-ingested, which must proceed so its item group is
        replaced.

        ``old_item_ids`` -- the items this call was going to REPLACE -- are
        deleted before returning. Refusing the write is not the same as doing
        nothing: the document's content changed to something already stored
        elsewhere, so its previous items are now stale. Leaving them would keep
        superseded text searchable, and (for a folder file, whose state row is
        then recorded with an empty group) leave them unreachable by the deleted-
        file path forever.

        This gate is exact-hash only, and complements rather than replaces the
        sweep: only the sweep catches a NEAR-duplicate (the same document edited
        slightly between two sources) or a duplicate that already exists, and it
        needs embeddings, so it can never run inline.

        The skip is recorded as a terminal ``ingestion_jobs`` row rather than a
        bare ``None`` return, so a caller can tell "already present" from
        "nothing to do" through the job status it already reads.
        """
        if not content_hash:
            return None
        # Cheap unlocked probe: "not a duplicate" is the overwhelmingly common
        # answer, and taking the write lock to learn it would serialize every
        # ingest behind every other one.
        if not self.store.find_doc_by_content_hash(
                content_hash, exclude_source_id=source_id):
            return None

        # Everything below is ONE write transaction, and that is load-bearing.
        # The gate reads a holder and then makes this source DEPEND on it, so the
        # holder must not be destroyable in between. BEGIN IMMEDIATE takes the
        # write lock, so a concurrent delete_source_cascade (also BEGIN IMMEDIATE,
        # on its own thread) waits rather than cascading away the very copy being
        # attached to. Without the lock the target is recorded as deduped while
        # its only surviving items are deleted, and the content is unrecoverable.
        self.store.db.execute("BEGIN IMMEDIATE")
        try:
            # Every holder in turn, first-written first: an earlier copy for
            # another audience must not hide a later one this source may join.
            # None left (vanished between the probe and the lock, or none for
            # this audience): fall through to a normal ingest.
            holder_items = None
            for holder in _doc_holders_by_content_hash(
                    self.store, content_hash, exclude_source_id=source_id):
                if self._outranks_holder(source_id, str(holder.get("source_type") or "")):
                    continue
                items = [row["id"] for row in self.store.db.execute(
                    "SELECT id FROM items WHERE content_hash = ? AND source_id = ?",
                    (content_hash, holder.get("source_id"))).fetchall()]
                # Never across audiences: a copy for another reader keeps its own
                # holder row (``knowledge/audience.py``), so no reader of this
                # source reads what the holder's owner wrote.
                if may_share_holder(self.store.db, items, source_id):
                    holder_items = items
                    break
            if holder_items is None:
                self.store.db.execute("COMMIT")
                return None
            if old_item_ids:
                if read_stamps is not None and any(
                        stamp != read_stamps[item_id]
                        for item_id, stamp in self.store.items_updated_at(old_item_ids).items()
                        if item_id in read_stamps):
                    self.store.db.execute("COMMIT")
                    return None
                self.store.delete_items_batch_in_txn(
                    list(old_item_ids), owner_source_id=source_id)
            # This source HAS a copy of the document -- it just does not need a second
            # physical one. Under "one document, many locations" that has to be recorded,
            # or the copy is invisible to the reference count: deleting the holder would
            # destroy the only items while this source's file still sits on disk, and the
            # content would vanish from the Library with nothing to bring it back.
            # Attaching costs nothing and makes the refusal safe.
            if source_id:
                for item_id in holder_items:
                    self.store.add_source_location_in_txn(item_id, source_id)
            job_id = uuid4().hex[:12]
            now = datetime.now().isoformat()
            self.store.db.execute(
                "INSERT INTO ingestion_jobs (id, source_id, status, items_total, "
                "items_processed, created_at, updated_at) "
                f"VALUES (?, ?, '{DUPLICATE_JOB_STATUS}', 0, 0, ?, ?)",
                (job_id, source_id, now, now))
            if source_id:
                # An upload stamps its row 'syncing' before the ingest and leaves the
                # terminal write to the pipeline; a refused ingest is the one end that
                # writes none. Compare-and-set, so a pause or an error stays.
                # shortcut: a row whose best-effort 'syncing' stamp failed still reads
                # 'pending' and is not moved; widen only if that stamp starts failing.
                self.store.db.execute(
                    "UPDATE sources SET sync_status = 'synced', last_synced = ? "
                    "WHERE id = ? AND sync_status = 'syncing'", (now, source_id))
            # The caller's terminal state row, written INSIDE this transaction.
            # After the COMMIT is too late: the row may not exist yet (a first-time
            # aggregate document), and a `delete_source_cascade` landing in the gap
            # reassigns the surviving item to this source and then has no row to
            # adopt it into -- `_adopt_reassigned_item` matches on
            # (source_id, hash), finds nothing, and returns silently. The row that
            # follows records an empty group while the source owns the item, which
            # is the strand this whole path exists to prevent. Inside the
            # transaction the cascade waits on the write lock, so it sees either no
            # claim at all or a claim WITH the row that names it. An exception here
            # rolls the gate back too, which is the correct pairing: the delete,
            # the claim and the record land together or not at all.
            if on_duplicate is not None:
                # The caller may track file identity in a different hash domain
                # (folder rows use raw bytes while items use extracted text).
                # Hand it the exact text hash the gate matched so transformed
                # documents can remain adoptable after this transaction commits.
                on_duplicate(content_hash)
            self.store.db.execute("COMMIT")
        except Exception:
            _sqlite_compat.rollback_if_open(self.store.db)
            raise
        # The in-txn delete swept orphaned entities the graph still holds; rebuild
        # it once the transaction is durable.
        if old_item_ids:
            self.store.reload_graph()
        logger.info(
            "Skipping ingest: identical content already in source %r (%s)",
            holder.get("source_name"), holder.get("source_type"))
        return job_id

    def _source_is_auto_added(self, source_id: str) -> bool:
        """True when this source was registered automatically, not chosen by the user.

        Read from the source row's own properties rather than passed in, because every
        auto path (today the agent aggregate) already marks itself and a caller-supplied flag would be one more thing each
        new path could forget. Failure is treated as NOT auto-added: a missing or
        malformed row must not silently start scrubbing a hand-registered folder.
        """
        try:
            row = self.store.db.execute(
                "SELECT properties FROM sources WHERE id = ?", (source_id,)).fetchone()
        except Exception:
            return False
        if not row or not row["properties"]:
            return False
        try:
            props = json.loads(row["properties"])
        except (TypeError, ValueError):
            return False
        return bool(isinstance(props, dict) and props.get(AUTO_ADDED_PROP))

    def _outranks_holder(self, source_id: str | None, holder_type: str) -> bool:
        """True when the incoming source must win over the current holder.

        "Already exists elsewhere" does not mean the existing copy is the one
        worth keeping. De-duplication ranks copies by ``PERSISTENT_SOURCE_TYPES``
        -- a folder, vault or wiki, something that re-syncs, outranks a transient
        one-shot upload or chat capture -- and this gate honours the same ranking
        so arrival order cannot invert it.

        So when a watched project folder holds content that currently lives only
        in a transient upload, the folder copy is allowed to land and the
        post-ingest sweep collapses the pair through ``pick_winner``, keeping the
        persistent copy. Otherwise the only searchable copy would sit in an upload
        whose deletion takes the content with it.

        Equal rank refuses, which is the cheap path: it skips the chunking and
        extraction the sweep would immediately undo.
        """
        if not source_id or holder_type in PERSISTENT_SOURCE_TYPES:
            return False
        row = self.store.db.execute(
            "SELECT source_type FROM sources WHERE id = ?", (source_id,)).fetchone()
        return bool(row) and str(row["source_type"] or "") in PERSISTENT_SOURCE_TYPES

    def _maybe_dedup(self, source_id: str, content_hash: str = "") -> None:
        """Collapse cross-source duplicates of the just-ingested document.

        Targeted (O(n)) -- compares only the new document against the corpus, not the
        whole corpus against itself. *content_hash* names the document just written:
        a source id alone is ambiguous once a source holds more than one document.
        Best-effort: a dedup failure must never fail an ingestion that already
        succeeded, so errors are swallowed (logged at debug). No-op when disabled.
        """
        if not self._dedup_enabled:
            return
        try:
            dedup_document(self.store, source_id, content_hash=content_hash or None,
                           apply=True)
        except Exception:
            logger.debug("Post-ingest dedup skipped", exc_info=True)

    def _record_harness_refusal(self, job_id: str, source_id: str,
                                content_hash: str, exc: BaseException, repair: bool = False) -> None:
        """Fail *job_id* on the LTS pool's harness refusal (RFC D6).

        The job ends ``failed`` with the refusal's remedy in ``error``, and the source
        reads ``error``. The source forgets *content_hash* when it holds it (a source
        this ingest created stores it up front), so the unchanged document is
        ingested again once the harness is fixed. Nothing else is written: the
        refusal arrives before any item, so the source's old items stay.

        *repair* is a re-read the caller selected (``read_stamps``, empty for a folder file
        a refusal left ``failed``): the document is as it was, so the job row goes and the
        source keeps its status. The caller tries again each sweep, and a refusal that
        lasts would otherwise add a failed job per sweep.
        """
        db = self.store.db
        if repair:
            db.execute("DELETE FROM ingestion_jobs WHERE id = ?", (job_id,))
            db.commit()
            return
        db.execute(
            "UPDATE ingestion_jobs SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
            (str(exc)[:2000], datetime.now().isoformat(), job_id))
        db.commit()
        self._mark_source_failed(source_id, content_hash)

    def _mark_source_failed(self, source_id: str, content_hash: str) -> None:
        """Stamp the source ``error`` and forget *content_hash* when it holds it.

        A source an ingest creates stores the document's hash up front, and the
        unchanged-hash check skips any later ingest of that same text. Kept after
        a failed or rolled-back ingest, it would make every retry of the same
        document a no-op, leaving the source with no items until the text
        changes. A source that already held another hash keeps it. Synchronous:
        run it inside the caller's off-loop hop.
        """

        # A delta under the store's write lock, never a snapshot rewrite: a
        # concurrent pause or scan stamp on the same row must survive.
        def _forget_hash(props: dict) -> str:
            if props.get('content_hash') == content_hash:
                props.pop('content_hash')
            return 'error'

        self.store.revise_source_properties(source_id, _forget_hash)

    @asynccontextmanager
    async def _ingestion_in_flight(self) -> AsyncIterator[None]:
        """Hold the store's ingestion gate for one whole ingest, entered off-loop.

        The deferred orphan sweep (``KnowledgeStore.reclaim_orphans``) runs in a
        ``maintenance_window`` that waits for every holder of this gate and
        holds new entrants off while it sweeps, so a source, its items and its
        entities' mentions are never half-written when the sweep reads them.
        Entry can block for the length of a running sweep, so it happens on a
        worker thread; exit is a lock-protected decrement and stays inline so a
        cancellation cannot skip it.

        Re-entrant per task: a caller that already holds the gate (a handler
        bracketing its lookup and the ingest call) does not take it again.
        The store gate holds NEW entrants off as soon as a maintenance window
        starts waiting for the current holders to drain, so a nested entry
        from a current holder would wait behind a window that is waiting for
        that very holder -- a stall the window's timeout ends only after
        ``MAINTENANCE_WAIT_SECS``. The depth lives in a context variable, which
        follows the task across ``asyncio.to_thread``.
        """
        depth = _INGESTION_GATE_DEPTH.get()
        if depth > 0:
            token = _INGESTION_GATE_DEPTH.set(depth + 1)
            try:
                yield
            finally:
                _INGESTION_GATE_DEPTH.reset(token)
            return
        # An admission handed on by the creating holder covers this first hold
        # only; it is spent here, so anything the task enters later waits like
        # any other entrant.
        admitted = _INGESTION_GATE_ADMITTED.get()
        if admitted:
            _INGESTION_GATE_ADMITTED.set(False)
        gate = self.store.ingestion_in_flight(admitted=admitted)
        await asyncio.to_thread(gate.__enter__)
        token = _INGESTION_GATE_DEPTH.set(1)
        try:
            yield
        finally:
            _INGESTION_GATE_DEPTH.reset(token)
            gate.__exit__(None, None, None)

    def ingestion_in_flight(self) -> AbstractAsyncContextManager[None]:
        """Hold the ingestion gate across a lookup-then-ingest span.

        Callers that look up an existing source and ingest into it later hold
        this across the whole span -- from the lookup through the
        ``ingest_file`` / ``ingest_text`` call -- so the deferred orphan sweep
        waits for them instead of reading the row between the two steps. The
        hold is re-entrant per task, so the ingest call's own entry inside the
        span neither counts twice nor waits behind a maintenance window that is
        waiting for this very holder.
        """
        return self._ingestion_in_flight()

    async def ingest_file(
        self,
        path: str,
        on_progress=None,
        original_name: str = "",
        namespace: str = "default",
        source_id: str = "",
        old_item_ids: list[str] | None = None,
        on_committed: Callable[[list[str]], None] | None = None,
        on_duplicate: Callable[[str], None] | None = None,
        *,
        embed_priority: int = PRIORITY_NORMAL,
        count_toward_import_budget: bool = True,
        import_budget_token: int | None = None,
        on_committed_in_txn: bool = False,
        include_paths: frozenset[str] | None = None,
        included: set[str] | None = None,
        expected_real: str | None = None,
        keep_edited_group: bool = False,
        read_stamps: dict[str, str] | None = None,
    ) -> str | None:
        """Full pipeline. Returns job_id, or None if content hash unchanged.

        Every write this ingest performs -- the source row when it creates one,
        the job row, items, entities and mentions -- runs under
        ``_ingestion_in_flight`` so the deferred orphan sweep waits for it rather
        than reading it half-written; the folder watcher and the artifact path
        both arrive here, so they are covered by the same bracket. A caller that
        passes an existing ``source_id`` looked that row up itself and holds
        ``ingestion_in_flight`` from that lookup through this call, so the
        sweep waits for the whole span.

        If source_id is provided, ingests into that existing source instead of
        creating a new one (used for remote source sync).
        If old_item_ids is provided, only those items are replaced (folder sources).
        Otherwise all items for the source are replaced (single-file sources).

        ``embed_priority`` is call-scoped so unattended watchers can use the
        reduced bulk pool without downgrading concurrent attended ingestion.

        ``on_committed`` receives the ids this call created -- collected at each
        write, never inferred from a before/after comparison of the source, which
        would also sweep up whatever another writer committed meanwhile. It runs
        INSIDE the finalize hop, on the success branch and only there, right
        after the old group is deleted. An aggregate source keyed by document has
        to record which document owns those ids, and doing it after this
        coroutine returns puts several awaits between the items becoming durable
        and the record that makes them replaceable -- each one a cancellation
        point that strands the items unowned. Passing the write in here gives it
        the same run-to-completion guarantee as the delete it belongs with.

        ``on_committed_in_txn`` goes one step further: ``on_committed`` then runs
        INSIDE the old group's delete transaction, so the delete and the caller's
        ownership write commit together or not at all. Run-to-completion covers a
        cancellation, not a hard kill or a raising callback; with two commits a
        failure between them persists "old group gone, new group named by no
        row", and the agent path's residue sweep would then read the new group as
        crash residue and delete the document's only copy. The callback must not
        commit or open a transaction of its own (it runs under the caller's
        ``BEGIN IMMEDIATE``); if it raises, the delete rolls back with it.

        ``on_duplicate`` is that same bargain for the branch where the pre-ingest
        gate REFUSES the write. It receives the extracted-text hash matched by the
        gate and runs inside the gate's transaction, recording whatever terminal
        state the caller keys by document. Leaving it to the caller is not merely riskier here than on the
        success branch, it is unsound: ``run_to_completion`` guarantees the gate
        finishes and then re-raises the cancellation, so a shutdown lands with the
        deletion and the location claim durable and the caller's write never
        reached.

        ``count_toward_import_budget`` gates and records this call against the
        cross-file explicit-import chunk budget (``knowledge.import_chunk_budget``).
        Explicit callers leave it True; the folder-watcher path passes False
        because it is already bounded by the per-sweep chunk budgets.

        ``keep_edited_group`` (passed by the callers the knowledge spec lists)
        keeps the old group when the user edited or archived one of its items
        after the gate hop read their ``updated_at``: that edit is newer than
        this read, so this read's chunks are dropped and ``on_committed``
        receives the kept group; the document's next read replaces it. With
        ``on_committed_in_txn`` the callback runs inside that check's
        transaction instead. ``read_stamps`` supplies an earlier baseline for
        named items, so a backfill keeps edits made since its selection.
        """
        # Cross-file cost ceiling for the explicit import paths. Reserved FIRST so
        # a refused import does no filesystem read, chunking or extraction, and a
        # reservation is held across the awaits below so concurrent imports cannot
        # each pass before any records (see ImportChunkBudget). Returns a token to
        # settle on success / release on any non-success exit; None when disabled
        # or for the watcher/artifact-sync paths.
        #
        # A caller that must answer the client BEFORE this runs -- the multipart
        # upload route, which replies 'processing' and ingests in the background --
        # reserves its own admission with :meth:`reserve_import_budget` and passes
        # ``count_toward_import_budget=False`` plus the token it holds. That flag is
        # not optional for such a caller, because a DISABLED budget admits with a
        # token of ``None``: leaving the flag True would send this call down the
        # reserve branch, entering the budget a SECOND time, and a budget enabled
        # between the two config reads would then refuse an upload already accepted
        # and discard its only staged copy. Ownership of whatever this ends up
        # holding transfers here -- the finally below settles or releases it.
        # The ingestion gate brackets the budget reservation and the whole impl,
        # so the deferred orphan sweep waits for every write this call performs.
        async with self._ingestion_in_flight(), self._whole_source(source_id, old_item_ids):
            budget_token = (
                import_budget_token
                if import_budget_token is not None
                else await self._enter_import_budget(count_toward_import_budget)
            )
            try:
                return await self._ingest_file_impl(
                    budget_token=budget_token,
                    path=path, on_progress=on_progress, original_name=original_name,
                    namespace=namespace, source_id=source_id, old_item_ids=old_item_ids,
                    on_committed=on_committed, on_duplicate=on_duplicate,
                    embed_priority=embed_priority, on_committed_in_txn=on_committed_in_txn,
                    include_paths=include_paths, included=included, expected_real=expected_real,
                    keep_edited_group=keep_edited_group, read_stamps=read_stamps,
                )
            finally:
                # Reclaim the reservation on EVERY exit that did not settle it: an
                # exception, but also the no-op success paths (content-hash unchanged,
                # dedup-refused) that return before any chunk work. settle() on the
                # chunking success path marks the token consumed, so this release is a
                # no-op there -- no double-counting. Without this, a no-op re-ingest
                # would strand its 50-chunk placeholder and falsely refuse real imports.
                self._import_budget.release(budget_token)

    async def _ingest_file_impl(
        self,
        *,
        budget_token: int | None,
        path: str,
        on_progress=None,
        original_name: str = "",
        namespace: str = "default",
        source_id: str = "",
        old_item_ids: list[str] | None = None,
        on_committed: Callable[[list[str]], None] | None = None,
        on_duplicate: Callable[[str], None] | None = None,
        embed_priority: int = PRIORITY_NORMAL,
        on_committed_in_txn: bool = False,
        include_paths: frozenset[str] | None = None,
        included: set[str] | None = None,
        expected_real: str | None = None,
        keep_edited_group: bool = False,
        read_stamps: dict[str, str] | None = None,
    ) -> str | None:
        p = Path(path)
        display_name = original_name or p.name
        # Separate copy for the two sinks a name is allowed to reach: the error
        # raised back to the caller who supplied it, and the audit record. It never
        # reaches the application log -- see the oversized branch below. display_name
        # is caller-supplied (an upload's filename, a folder file's name, a document
        # title) and a name is free-form enough to carry a credential, so both of
        # those sinks take the redacted form. The stored display_name is untouched --
        # it is the document's title. No ``or`` fallback: _redact returns its input
        # unchanged when falsy, so a fallback could only ever re-yield the same empty
        # string while handing static analysis a genuine unredacted edge.
        log_name = _redact(display_name)
        ext = (Path(original_name).suffix if original_name else p.suffix).lower()

        # Defense-in-depth: refuse sensitive paths before any filesystem access
        # (size stat below, reader.read after), even though callers pre-filter.
        resolved = await asyncio.to_thread(lambda: str(p.resolve()))
        if is_sensitive_path(path) or is_sensitive_path(resolved):
            sel().log_tool_invocation(
                session_key="ingestion", agent="knowledge-ingest",
                tool_name="knowledge.ingest_denied", outcome="denied",
                resources=f"source_id={source_id} file={log_name} reason=sensitive_path",
            )
            raise PermissionError(f"Refusing to ingest sensitive path: {log_name}")

        # Size guard BEFORE reading: chunking a very large file is CPU-bound and
        # can hang gateway startup for 25s+ with only a raw faulthandler
        # dump (no actionable error). Skip with a clear WARNING naming the file.
        limit_mb = _max_ingest_file_mb()
        try:
            file_size = await asyncio.to_thread(os.path.getsize, path)
        except OSError:
            file_size = 0
        if limit_mb > 0 and file_size > limit_mb * _MB:
            msg = (
                f"Skipping oversized file '{log_name}' "
                f"({file_size / _MB:.1f} MB > knowledge.max_ingest_file_mb={limit_mb:g} MB); "
                f"raise knowledge.max_ingest_file_mb in config to ingest it"
            )
            # The name goes to the caller and the audit record, NOT to the log. A
            # document name is caller-supplied and free-form enough to carry a
            # credential, and the application log is the one sink of the three with
            # no redaction contract and the widest reach (files, aggregators, and
            # anyone with host access). The size, the limit and the source id are
            # enough to act on: they say what to raise and which source to look at,
            # and the SEL event below carries the redacted name for the audit trail.
            logger.warning(
                "Skipping oversized file for source_id=%s (%.1f MB > "
                "knowledge.max_ingest_file_mb=%g MB); raise "
                "knowledge.max_ingest_file_mb in config to ingest it",
                source_id or "(new)", file_size / _MB, limit_mb,
            )
            sel().log_tool_invocation(
                session_key="ingestion", agent="knowledge-ingest",
                tool_name="knowledge.ingest_denied", outcome="denied",
                resources=(f"source_id={source_id} file={log_name} "
                           f"reason=oversized size_mb={file_size / _MB:.1f} limit_mb={limit_mb:g}"),
            )
            raise FileTooLargeError(msg)

        # 1. Read (offloaded: readers do synchronous whole-file parsing -- pdfplumber,
        # python-docx, etc. -- which must not block the event loop on a large file)
        if on_progress:
            on_progress('reading', 0, 1)
        try:
            text, meta = await asyncio.to_thread(
                self.reader.read, path, include_paths=include_paths, included=included,
                **({"expected_real": expected_real} if expected_real is not None else {}))
        except PermissionError:
            # The reader's refusal of the open descriptor (sensitive, unnamed, or
            # not the approved path) is a permission decision too, so it is audited
            # like the name-level refusal above.
            sel().log_tool_invocation(
                session_key="ingestion", agent="knowledge-ingest",
                tool_name="knowledge.ingest_denied", outcome="denied",
                resources=f"source_id={source_id} file={log_name} reason=descriptor_path",
            )
            raise
        if original_name and meta.get('title') == p.stem:
            # The reader titles a document by the stem of the path it read. An
            # upload is read from a staging copy (``kn_<hex>``), so its title is
            # the name the caller gave, as ``display_name`` already is.
            meta['title'] = Path(original_name).stem
        if meta.get('format') == 'error':
            raise RuntimeError(f"Failed to read {path}: {meta.get('error')}")

        # Content the user never explicitly chose to index gets its secrets scrubbed
        # BEFORE anything else sees it. A hand-registered folder is a deliberate act;
        # an auto-registered one is not, so a credential sitting in a project runbook
        # would otherwise reach the extraction worker and the index without anyone
        # having agreed to it. This is the same scrub the artifact path already applies
        # to its body, in the same position -- ahead of the hash, so the stored text
        # and its identity agree and a re-scan is stable.
        # Offloaded like every other store touch in this method: the helper is a
        # plain `def` that runs a SELECT one frame down, so on the loop it is the
        # interprocedural take no name-based AST scan can see. Kept out of an
        # `and` chain so the offloaded call's return type is inferred on its own.
        if source_id:
            if await asyncio.to_thread(self._source_is_auto_added, source_id):
                text = _redact_for_ingest(text)

        # 2. Hash check + source resolution
        content_hash = hashlib.sha256(text.encode()).hexdigest()
        _old_item_ids: list[str] = old_item_ids if old_item_ids is not None else []
        # Replace-all paths defer the full-source _old_item_ids read into the
        # off-loop gate hop below: it materializes the source's whole item-id
        # set, which is seconds of blocking SQLite on a large library.
        resolve_old_group = False
        if source_id:
            # Ingest into existing source (remote sync path)
            if old_item_ids is None:
                # Single-file/remote source: replace all items for this source
                resolve_old_group = True
            props: dict[str, object] = {}
            src_row = await asyncio.to_thread(
                lambda: self.store.db.execute(
                    "SELECT uri, properties FROM sources WHERE id = ?", (source_id,)).fetchone())
            uri = src_row["uri"] if src_row else display_name
            props = json.loads(src_row["properties"] or "{}") if src_row else {}
        else:
            # Local file path: find or create source by URI. Reuse the path
            # resolved off the loop for the sensitive-path check above: a second
            # resolve() here would stat the disk on the event loop.
            uri = resolved
            existing = await asyncio.to_thread(self.store.get_source_by_uri, uri)
            if existing:
                props = json.loads(existing.get('properties', '{}')) if isinstance(existing.get('properties'), str) else existing.get('properties', {})
                if props.get('content_hash') == content_hash:
                    return None
                source_id = existing['id']
                resolve_old_group = True
            else:
                props = {}
                source_id = await asyncio.to_thread(functools.partial(
                    self.store.add_source,
                    name=display_name, source_type='local_file', uri=uri,
                    properties={'content_hash': content_hash, **meta},
                ))

        # 3. Job record
        # One hop for the whole gate: it resolves the pre-existing item group
        # (a full-source read, just ahead of the gate's own transaction),
        # deletes the superseded items, attaches the location and writes the
        # terminal job row, and its delete rebuilds the entity graph — seconds
        # of blocking SQLite on a large library.
        def _gate() -> tuple[str | None, list[str], dict[str, str] | None]:
            ids = self._resolve_old_item_ids(source_id) if resolve_old_group else _old_item_ids
            dupe = self._skip_as_duplicate(
                content_hash, source_id, ids, on_duplicate=on_duplicate, read_stamps=read_stamps)
            # Taken before extraction: an edit after this read is what keeps the old group.
            stamps = self.store.items_updated_at(ids) if keep_edited_group and ids and not dupe else None
            if stamps is not None and read_stamps is not None:
                stamps = {i: read_stamps.get(i, stamp) for i, stamp in stamps.items()}
            return dupe, ids, stamps

        dupe_job, _old_item_ids, old_stamps = await run_to_completion(_gate)
        if dupe_job:
            return dupe_job
        job_id = uuid4().hex[:12]
        now = datetime.now().isoformat()

        # The row below is what every later step keys off, and the failure
        # handler at the bottom of this method assumes it exists — so it travels
        # as a run_to_completion hop, not a bare to_thread: a cancellation
        # arriving while the work item is still queued would drop the INSERT and
        # leave the body writing progress against a job row nobody created.
        def _insert_job() -> None:
            self.store.db.execute(
                "INSERT INTO ingestion_jobs (id, source_id, status, created_at, updated_at) VALUES (?, ?, 'processing', ?, ?)",
                (job_id, source_id, now, now))
            self.store.db.commit()

        await run_to_completion(_insert_job)

        # The job row above is persisted as 'processing' BEFORE any fallible
        # work runs, and nothing below ever wrote 'failed' on an uncaught
        # exception — so any crash between here and finalize (chunker,
        # extractor, DB error) stranded the job in 'processing' forever and
        # the folder-watcher retried the file every scan. Mark the job failed
        # on the way out and re-raise; callers keep seeing the original error.
        try:
            return await self._ingest_file_body(
                job_id=job_id, source_id=source_id, props=props, meta=meta,
                ext=ext, text=text, uri=uri, content_hash=content_hash,
                display_name=display_name, namespace=namespace,
                old_item_ids=old_item_ids,
                _old_item_ids=_old_item_ids, path=path, on_progress=on_progress,
                embed_priority=embed_priority, on_committed=on_committed,
                budget_token=budget_token,
                on_committed_in_txn=on_committed_in_txn,
                old_stamps=old_stamps,
            )
        except Exception as exc:
            if _is_harness_refusal(exc):
                try:
                    await run_to_completion(functools.partial(
                        self._record_harness_refusal, job_id, source_id, content_hash, exc,
                        repair=read_stamps is not None))
                except Exception:  # noqa: BLE001 - never mask the original error
                    logger.warning("failed to mark ingestion job %s failed", job_id, exc_info=True)
                raise
            try:
                # Also a run_to_completion hop: this is the write that stops the
                # folder watcher retrying the file every scan, so a cancellation
                # arriving while this hop is awaited must not drop it. (The
                # `except Exception` above never sees CancelledError itself --
                # this is about the await inside the handler, not the failure
                # that got us here.)
                def _mark_failed() -> None:
                    self.store.db.execute(
                        "UPDATE ingestion_jobs SET status = 'failed', updated_at = ? WHERE id = ?",
                        (datetime.now().isoformat(), job_id))
                    self.store.db.commit()
                    self._mark_source_failed(source_id, content_hash)

                await run_to_completion(_mark_failed)
            except Exception:  # noqa: BLE001 - never mask the original error
                logger.warning("failed to mark ingestion job %s failed", job_id, exc_info=True)
            raise

    async def _ingest_file_body(self, *, job_id, source_id, props, meta, ext, text,
                                uri, content_hash, display_name, namespace,
                                old_item_ids, _old_item_ids, path,
                                on_progress, embed_priority,
                                on_committed=None, budget_token=None,
                                on_committed_in_txn=False, old_stamps=None) -> str | None:
        """Chunk/extract/store/finalize — split out so ingest_file can mark the
        pre-inserted job row 'failed' on ANY exception in one place."""
        # 4. Chunk (use per-source chunk size if configured)
        chunker = self.chunker
        chunk_size = props.get("chunk_size")
        chunk_overlap = props.get("chunk_overlap")
        if chunk_size or chunk_overlap:
            chunker = HeadingAwareChunker(
                target_size=_coerce_chunk_param(chunk_size, CHUNK_TOKEN_SIZE, minimum=1),
                overlap=_coerce_chunk_param(chunk_overlap, CHUNK_OVERLAP, minimum=0),
            )
        is_markdown = ext in MARKDOWN_EXTS
        # Chunking is CPU-bound (recursive separator splitting); offloaded so a
        # large document can't block the event loop past the loop watchdog.
        chunks = await asyncio.to_thread(_run_chunker, chunker, ext, text, uri)

        total = len(chunks)

        def _set_total() -> None:
            self.store.db.execute(
                "UPDATE ingestion_jobs SET items_total = ? WHERE id = ?", (total, job_id))
            self.store.db.commit()

        await asyncio.to_thread(_set_total)

        # 5. Extract all chunks in batch via pool
        chunk_contents = [chunk['content'] for chunk in chunks]
        with extraction_source(source_id):
            extractions = await self.extractor.extract_batch(chunk_contents)

        # What THIS call wrote, collected at the write itself rather than
        # inferred from a before/after comparison of the source. `import_bundle`
        # writes into the same aggregate in its own transaction and under no
        # shared lock, so anything it commits while this ingest is awaiting would
        # be attributed here -- handing a document delete authority over
        # knowledge it never created.
        created_item_ids: list[str] = []
        processed = 0
        for i, (chunk, extraction) in enumerate(zip(chunks, extractions)):
            try:
                extraction['summary'] = _redact(extraction.get('summary'))
                for ent in extraction.get('entities', []):
                    ent['name'] = _redact(ent.get('name')) or ''
                    ent['description'] = _redact(ent.get('description'))
                item_title = (
                    _redact(extraction.get('title'))
                    or _first_line_title(chunk['content'])
                    or f"{Path(display_name).stem} chunk {i}"
                )
                item_tags = ['content_type:markdown'] if is_markdown else None

                # add_item opens its own BEGIN/COMMIT and add_source_location
                # commits on the same autocommit connection, so on the loop each
                # blocked every other session's turn for the connection's whole
                # busy timeout — the defect the store's on-loop guard reports
                # from here.
                #
                # ONE run_to_completion unit, and both properties matter:
                #
                # *Uncancellable*, because to_thread does not stop a worker that
                # has already started. A cancellation landing between add_item's
                # COMMIT and this coroutine resuming would skip the append (and
                # every finalizer above it), leaving a searchable item that no
                # rollback can name. run_to_completion drains the hop instead, so
                # the commit and the record of it cannot come apart.
                #
                # *One unit*, because the append must sit BETWEEN the two writes:
                # a chunk whose location write raises has to already be in
                # created_item_ids or the partial-failure rollback leaves the
                # item orphaned. The hop keeps that ordering.
                def _write_chunk() -> str:
                    new_id = self.store.add_item(
                        title=item_title,
                        content=chunk['content'],
                        item_type=extraction.get('category', 'document'),
                        source_id=source_id,
                        chunk_index=chunk.get('chunk_index', i),
                        summary=extraction.get('summary'),
                        namespace=namespace,
                        tags=item_tags,
                        content_hash=content_hash,
                        extraction_failed=extraction_failed(extraction),
                    )
                    created_item_ids.append(new_id)
                    mark_partial(self.store, new_id, chunk.get('partial'))
                    self.store.add_source_location(
                        item_id=new_id, source_id=source_id,
                        chunk_range=f"{chunk.get('line_start', 0)}-{chunk.get('line_end', 0)}",
                        section_title=chunk.get('section_title'),
                    )
                    return new_id

                item_id = await run_to_completion(_write_chunk)
                # Entity storage can be O(entities): until the alias index is
                # built find_entity falls back to a full-table alias scan, and
                # each add_entity/add_mention/add_entity_relation
                # commits + mutates the graph. On a many-entity chunk this blocked
                # the asyncio loop past the 25s watchdog (loop-stall crash dumps,
                # dashboard "connection lost"). Offloaded: the graph is RLock-guarded
                # and sqlite connections are thread-local, so this is thread-safe.
                await asyncio.to_thread(self._store_entities, extraction, item_id)
                await self._embed_item(
                    item_id,
                    item_title,
                    extraction.get('summary'),
                    chunk['content'],
                    embed_priority=embed_priority,
                )
                processed += 1
            except Exception:
                logger.exception("Failed to process chunk %d of %s", i, path)
            if on_progress:
                on_progress('extracting', i + 1, total)

        # 6. Finalize
        now = datetime.now().isoformat()
        kept = False  # the old group stayed: an item was edited during this read

        def _finalize() -> None:
            nonlocal kept
            # Runs OFF the loop as ONE hop: delete_items_batch rebuilds the entire
            # entity graph (store._load_graph) inside its own BEGIN/COMMIT, which
            # wedged the event loop past the stall watchdog on large libraries.
            # The delete and the state finalization travel together so a
            # cancellation (gateway shutdown) lands entirely before or entirely
            # after this hop -- a delete that commits while sync_status/job
            # finalization is skipped would make the next scan re-ingest
            # alongside the already-committed new items (duplicates). The
            # worker's thread-local connection is autocommit
            # (isolation_level=None), so no enclosing transaction spans this,
            # and WAL + busy_timeout=10000 rides out write-lock contention.
            if processed == total:
                if old_stamps:
                    group, kept = self.store.delete_group_unless_edited(
                        old_stamps, created_item_ids, owner_source_id=source_id,
                        in_txn=on_committed if on_committed_in_txn else None)
                    if kept:
                        logger.info("Kept the indexed group of a file in source_id=%s: one of "
                                    "its items was edited while its new version was extracted",
                                    source_id)
                    if on_committed is not None and not on_committed_in_txn:
                        on_committed(group)
                elif on_committed is not None and on_committed_in_txn:
                    # ONE transaction for the old group's delete and the
                    # caller's ownership write (see ingest_file). Two commits
                    # leave a window where a crash or a raising callback
                    # persists the old group deleted and the new group owned
                    # by no row.
                    self.store.db.execute("BEGIN IMMEDIATE")
                    try:
                        if _old_item_ids:
                            self.store.delete_items_batch_in_txn(
                                _old_item_ids, owner_source_id=source_id)
                        on_committed(list(created_item_ids))
                        self.store.db.execute("COMMIT")
                    except BaseException:
                        _sqlite_compat.rollback_if_open(self.store.db)
                        raise
                    if _old_item_ids:
                        # The duty delete_items_batch_in_txn hands its caller.
                        self.store.reload_graph()
                else:
                    self.store.delete_items_batch(_old_item_ids, owner_source_id=source_id)
                    if on_committed is not None:
                        on_committed(list(created_item_ids))
                # A key DELTA onto the row's current blob, in one write-locked
                # take with the status and timestamp: the sync scheduler's
                # outcome writers land on this same row from their own worker
                # threads, and a whole-blob rewrite from the snapshot ``props``
                # taken at ingest start would resurrect that snapshot over
                # whatever they committed since. revise_source_properties
                # documents the serialization.
                self.store.merge_source_properties(
                    source_id, set_keys={'content_hash': content_hash, **meta},
                    sync_status='synced', last_synced=now)
            elif processed < total:
                # Partial failure: remove only items created during THIS ingestion
                # call, taken from the write itself -- a before/after re-read of
                # the source would also sweep anything a concurrent import_bundle
                # committed into the same aggregate source while this ingest was
                # awaiting. Deliberately NOT owner-scoped: these are chunks of an
                # INCOMPLETE write, and a concurrent identical ingest whose
                # duplicate gate attached to them mid-flight recorded the whole-
                # document hash as satisfied -- detaching would leave it holding
                # a truncated document that no rescan ever repairs (hash reads
                # unchanged). Destroyed outright, its claim ends up naming an
                # empty group, which the doc-state recovery paths treat as "re-
                # attempt", so the next scan restores a complete copy.
                self.store.delete_items_batch(list(created_item_ids))
                self._mark_source_failed(source_id, content_hash)
            self.store.db.execute(
                "UPDATE ingestion_jobs SET status = ?, items_processed = ?, updated_at = ? WHERE id = ?",
                (_job_status(processed, total), processed, now, job_id))
            record_failed_extractions(self.store, job_id, extractions, processed, kept)
            self.store.db.commit()

        await run_to_completion(_finalize)
        if processed == total:
            # File-level summary from chunk summaries. Best-effort, and AFTER the
            # finalize hop so a failure or cancel here cannot strand the job row.
            try:
                await self.generate_source_summary(source_id)
            except Exception as exc:
                logger.warning("Source summary generation failed for source_id=%s: %s",
                               source_id, type(exc).__name__)
        # Cross-source dedup for whole-source ingests (upload / remote / chat). Folder-file
        # ingests (old_item_ids is a list) are swept by FolderWatcher at end of scan. A
        # kept group is left alone: a collapse could delete the edit it was kept for.
        if processed == total and old_item_ids is None and not kept:
            # dedup_document can merge entities -> _load_graph (full graph
            # rebuild). Offloaded so a large source's dedup cannot stall the loop
            # (RLock-guarded graph + thread-local sqlite make this thread-safe).
            await asyncio.to_thread(self._maybe_dedup, source_id, content_hash)

        # Reconcile the reservation to the real chunk count ONLY now, after the
        # fallible finalize succeeded -- settling earlier would leave a failed
        # import charged (its exception releases via ingest_file's finally, but a
        # settled token never releases). total is the extraction cost actually
        # incurred (extract_batch ran on every chunk). No-op when token is None.
        self._import_budget.settle(budget_token, total)
        return job_id

    async def ingest_text(self, text: str, title: str, source_type: str = 'manual',
                          source_id: str | None = None,
                          old_item_ids: list[str] | None = None,
                          on_duplicate: Callable[[str], None] | None = None) -> str | None:
        """Ingest raw text (dashboard drop, chat, or a shared aggregate source).

        Without ``source_id`` the source is found-or-created by a
        content-hash-derived URI (legacy dashboard-drop behaviour: each
        distinct body is its own source). With ``source_id`` the text is
        ingested into that existing source:

        * ``old_item_ids is None`` -> replace *all* items for the source
          (single-text / remote-sync source).
        * ``old_item_ids`` provided -> replace only that item group, leaving
          the source's other item groups untouched. This is what lets one
          source hold many independently-replaceable documents -- the
          aggregate "Artifacts" source keys a group per artifact slug, exactly
          as a folder source keys a group per file.

        Either way an old item edited while the text is extracted keeps the old
        group, as ``ingest_file``'s ``keep_edited_group`` does.

        Every caller of this method is a deliberate import, so it always counts
        against the cross-file explicit-import chunk budget
        (``knowledge.import_chunk_budget``). :meth:`ingest_file` takes a
        ``count_toward_import_budget`` opt-out because the watcher and
        artifact-sync sweeps reach it and carry their own bounds; nothing reaches
        this one that way.
        """
        # Cross-file cost ceiling. Reserved first (held across the awaits below so
        # concurrent imports cannot each pass before any records); token settled on
        # success, released on any non-success exit.
        # Same gate as ingest_file: the deferred orphan sweep waits for the
        # whole ingest.
        async with self._ingestion_in_flight():
            budget_token = await self._enter_import_budget(True)
            try:
                return await self._ingest_text_impl(
                    text, title, source_type=source_type, source_id=source_id,
                    old_item_ids=old_item_ids, on_duplicate=on_duplicate,
                    budget_token=budget_token,
                )
            finally:
                # Reclaim on every non-settling exit, including the no-op success
                # paths (unchanged hash, dedup-refused). settle() on the chunk path
                # consumes the token so this release is a no-op there. See ingest_file.
                self._import_budget.release(budget_token)

    async def _ingest_text_impl(self, text: str, title: str, source_type: str = 'manual',
                                source_id: str | None = None,
                                old_item_ids: list[str] | None = None,
                                on_duplicate: Callable[[str], None] | None = None,
                                budget_token: int | None = None) -> str | None:
        content_hash = hashlib.sha256(text.encode()).hexdigest()

        # Resolve the source and the prior item ids this call should replace.
        _old_item_ids: list[str] = old_item_ids if old_item_ids is not None else []
        # Replace-all paths defer the full-source _old_item_ids read into the
        # off-loop gate hop below: it materializes the source's whole item-id
        # set, which is seconds of blocking SQLite on a large library.
        resolve_old_group = False
        # A text dropped with no source of its own is keyed by its hash: the
        # source's ``content_hash`` is what makes a repeat drop a no-op.
        hash_keyed_source = source_id is None
        if source_id is None:
            uri = f"{source_type}://{content_hash[:16]}"
            existing = await asyncio.to_thread(self.store.get_source_by_uri, uri)
            if existing:
                props = json.loads(existing.get('properties', '{}')) if isinstance(existing.get('properties'), str) else existing.get('properties', {})
                if props.get('content_hash') == content_hash:
                    return None  # unchanged
                source_id = existing['id']
                resolve_old_group = True
            else:
                source_id = await asyncio.to_thread(functools.partial(
                    self.store.add_source,
                    name=title, source_type=source_type, uri=uri,
                    properties={'content_hash': content_hash},
                ))
        elif old_item_ids is None:
            # Existing source, replace-all (single-text / remote-sync source).
            resolve_old_group = True

        # One hop for the whole gate: it resolves the pre-existing item group
        # (a full-source read, just ahead of the gate's own transaction),
        # deletes the superseded items, attaches the location and writes the
        # terminal job row, and its delete rebuilds the entity graph — seconds
        # of blocking SQLite on a large library.
        def _gate() -> tuple[str | None, list[str], dict[str, str] | None]:
            ids = self._resolve_old_item_ids(source_id) if resolve_old_group else _old_item_ids
            dupe = self._skip_as_duplicate(content_hash, source_id, ids, on_duplicate=on_duplicate)
            # As in ingest_file's keep_edited_group: an edit after this read keeps the old group.
            return dupe, ids, self.store.items_updated_at(ids) if ids and not dupe else None

        dupe_job, _old_item_ids, old_stamps = await run_to_completion(_gate)
        if dupe_job:
            return dupe_job

        job_id = uuid4().hex[:12]
        now = datetime.now().isoformat()

        # run_to_completion, not a bare to_thread: every step below keys off this
        # row, so a cancellation landing while the work item is still queued must
        # not be able to drop the INSERT (see ingest_file).
        def _insert_job() -> None:
            self.store.db.execute(
                "INSERT INTO ingestion_jobs (id, source_id, status, created_at, updated_at) VALUES (?, ?, 'processing', ?, ?)",
                (job_id, source_id, now, now))
            self.store.db.commit()

        await run_to_completion(_insert_job)

        try:
            chunks = await asyncio.to_thread(self.chunker.chunk, text)
            total = len(chunks)
            chunk_contents = [chunk['content'] for chunk in chunks]
            with extraction_source(source_id):
                extractions = await self.extractor.extract_batch(chunk_contents)
        except Exception as exc:
            # Either way the job ends 'failed' and this ingest's hash is
            # forgotten, as in ingest_file: a job left 'processing' is never
            # finished, and a kept hash blocks retrying the same text.
            if _is_harness_refusal(exc):
                await run_to_completion(functools.partial(
                    self._record_harness_refusal, job_id, source_id, content_hash, exc))
            else:
                def _mark_failed() -> None:
                    self.store.db.execute(
                        "UPDATE ingestion_jobs SET status = 'failed', updated_at = ? WHERE id = ?",
                        (datetime.now().isoformat(), job_id))
                    self.store.db.commit()
                    self._mark_source_failed(source_id, content_hash)

                try:
                    await run_to_completion(_mark_failed)
                except Exception:  # noqa: BLE001 - never mask the original error
                    logger.warning("failed to mark ingestion job %s failed", job_id, exc_info=True)
            raise

        # What THIS call wrote, collected at the write itself rather than
        # inferred from a before/after comparison of the source -- a snapshot
        # diff would also attribute anything a concurrent writer (e.g.
        # import_bundle) commits into the same aggregate source while this
        # ingest is awaiting, handing this call delete authority over
        # knowledge it never created (critical for the aggregate Artifacts
        # source, where many item groups share one source_id).
        created_item_ids: list[str] = []
        processed = 0
        for i, (chunk, extraction) in enumerate(zip(chunks, extractions)):
            try:
                extraction['summary'] = _redact(extraction.get('summary'))
                for ent in extraction.get('entities', []):
                    ent['name'] = _redact(ent.get('name')) or ''
                    ent['description'] = _redact(ent.get('description'))

                # ONE uncancellable unit, for both reasons spelled out in
                # _ingest_file_body: a cancellation must not be able to land
                # between the COMMIT and the record of it, and the append has to
                # sit BETWEEN the two writes so a failing location write still
                # leaves the item nameable by the partial-failure rollback.
                def _write_chunk() -> str:
                    new_id = self.store.add_item(
                        title=chunk.get('section_title') or f"{title} chunk {i}",
                        content=chunk['content'],
                        item_type=extraction.get('category', 'document'),
                        source_id=source_id,
                        chunk_index=chunk.get('chunk_index', i),
                        summary=extraction.get('summary'),
                        content_hash=content_hash,
                        extraction_failed=extraction_failed(extraction),
                    )
                    created_item_ids.append(new_id)
                    mark_partial(self.store, new_id, chunk.get('partial'))
                    self.store.add_source_location(
                        item_id=new_id, source_id=source_id,
                        chunk_range=f"{chunk.get('line_start', 0)}-{chunk.get('line_end', 0)}",
                        section_title=chunk.get('section_title'),
                    )
                    return new_id

                item_id = await run_to_completion(_write_chunk)
                # Entity storage can be O(entities): until the alias index is
                # built find_entity falls back to a full-table alias scan, and
                # each add_entity/add_mention/add_entity_relation
                # commits + mutates the graph. On a many-entity chunk this blocked
                # the asyncio loop past the 25s watchdog (loop-stall crash dumps,
                # dashboard "connection lost"). Offloaded: the graph is RLock-guarded
                # and sqlite connections are thread-local, so this is thread-safe.
                await asyncio.to_thread(self._store_entities, extraction, item_id)
                await self._embed_item(
                    item_id,
                    chunk.get('section_title') or f"{title} chunk {i}",
                    extraction.get('summary'),
                    chunk['content'],
                )
                processed += 1
            except Exception:
                logger.exception("Failed to process chunk %d of text '%s'", i, title)

        now = datetime.now().isoformat()
        kept = False  # as in _ingest_file_body

        def _finalize() -> None:
            nonlocal kept
            # ONE off-loop hop for the delete + state finalization, mirroring
            # _ingest_file_body: delete_items_batch rebuilds the entity graph and
            # cannot run on the loop, and splitting it from the finalization
            # would let a cancellation commit the delete while leaving the job
            # 'processing' and the source unsynced (re-ingest -> duplicates).
            # Worker connection is autocommit; WAL + busy_timeout absorb
            # write-lock contention.
            if processed == total:
                if old_stamps:
                    _, kept = self.store.delete_group_unless_edited(
                        old_stamps, created_item_ids, owner_source_id=source_id)
                    if kept:
                        logger.info("Kept the indexed group of a text in source_id=%s: one of "
                                    "its items was edited while its new version was extracted",
                                    source_id)
                else:
                    self.store.delete_items_batch(_old_item_ids, owner_source_id=source_id)
                # A hash-keyed text restores the hash a failed attempt forgot,
                # or every repeat drop re-ingests; a key delta, as in
                # _ingest_file_body. The store's take also keeps a pause
                # clicked during this ingest.
                self.store.merge_source_properties(
                    source_id,
                    set_keys={'content_hash': content_hash} if hash_keyed_source else None,
                    sync_status='synced', last_synced=now)
            elif processed < total:
                # Partial failure: remove only items created during THIS call so we
                # never delete another item group sharing this source_id. Taken
                # from the write itself, not a before/after re-read of the source
                # (which would misattribute concurrent writers' items).
                # Deliberately NOT owner-scoped -- see _ingest_file_body: chunks
                # of an incomplete write must be destroyed, not detached to a
                # duplicate-gate attacher, or that attacher keeps a truncated
                # document its unchanged hash never lets a rescan repair.
                self.store.delete_items_batch(list(created_item_ids))
                self._mark_source_failed(source_id, content_hash)
            self.store.db.execute(
                "UPDATE ingestion_jobs SET status = ?, items_total = ?, items_processed = ?, updated_at = ? WHERE id = ?",
                (_job_status(processed, total), total, processed, now, job_id))
            record_failed_extractions(self.store, job_id, extractions, processed, kept)
            self.store.db.commit()

        await run_to_completion(_finalize)
        if processed == total:
            # Best-effort, and AFTER the finalize hop so a failure or cancel here
            # cannot strand the job row.
            try:
                await self.generate_source_summary(source_id)
            except Exception as exc:
                logger.warning("Source summary generation failed for source_id=%s: %s",
                               source_id, type(exc).__name__)
        # Cross-source dedup for whole-source ingests (upload / remote / chat).
        # Group-level replaces (old_item_ids provided -- e.g. a single artifact's
        # group within the aggregate Artifacts source) defer to the folder-scan
        # dedup sweep, mirroring ingest_file, so one artifact edit doesn't rescan
        # the entire aggregate source. A kept group is left alone, as in ingest_file.
        if processed == total and old_item_ids is None and not kept:
            # dedup_document can merge entities -> _load_graph (full graph
            # rebuild). Offloaded so a large source's dedup cannot stall the loop
            # (RLock-guarded graph + thread-local sqlite make this thread-safe).
            await asyncio.to_thread(self._maybe_dedup, source_id, content_hash)

        # Settle only after the fallible finalize succeeded (see _ingest_file_body):
        # a failure before here releases via ingest_text's finally instead of
        # staying charged. No-op when token is None.
        self._import_budget.settle(budget_token, total)
        return job_id

    def get_job_status(self, job_id: str) -> dict | None:
        row = self.store.db.execute("SELECT * FROM ingestion_jobs WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def _store_entities(self, extraction: dict, item_id: str):
        """Resolve identity conservatively, then store mentions and relations.

        Canonical names retain priority. Alias bridges require matching types,
        supported disjoint scripts, no short Latin abbreviation endpoint, and
        one unique eligible target across both bridge routes. Retrieval aliases
        remain broader than identity evidence. Only canonical reuse enriches
        all aliases; alias-to-canonical reuse teaches the incoming name alone.
        """
        entity_map: dict[str, str] = {}  # name -> entity_id
        # An alias joins this document's mention to an entity only when every
        # reader of the document already reads that entity (knowledge/audience.py).
        readers = document_readers(self.store.db, item_id)

        def readable(entity: dict, text: bool) -> bool:
            return entity_readable_by_all(self.store.db, entity['id'], readers, text=text)

        for ent in extraction.get('entities', []):
            raw_name = ent.get('name', '')
            if not isinstance(raw_name, str):
                continue
            name = raw_name.strip()
            if not sqlite_text(name):
                continue

            # Probe one beyond the storage cap: a discarded alias may name a
            # competing target, so a truncated set cannot establish uniqueness.
            probed_aliases = _coerce_aliases(
                ent.get('aliases', []), name, limit=MAX_ENTITY_ALIASES + 1
            ) or []
            aliases_complete = len(probed_aliases) <= MAX_ENTITY_ALIASES
            aliases = probed_aliases[:MAX_ENTITY_ALIASES]
            if not aliases_complete:
                logger.warning(
                    'alias identity reuse skipped for an entity of %r: alias evidence exceeds limit',
                    item_id,
                )
            existing, resolution_tier = resolve_entity(
                self.store, name, ent.get('type') or 'concept', aliases,
                aliases_complete=aliases_complete,
                readable=readable,
            )
            created = None
            if not existing:
                existing, resolution_tier, created = resolve_or_add_entity(
                    self.store, name, ent.get('type') or 'concept', aliases,
                    aliases_complete=aliases_complete,
                    description=ent.get('description'),
                    item_id=item_id,
                    readable=readable,
                )

            if existing:
                eid = existing['id']
                if resolution_tier == 1:
                    # Canonical match: enrich with incoming aliases only.
                    # 'name' is always dropped by add_entity_aliases (it equals
                    # the canonical name), so including it wastes a lock
                    # acquisition per entity.
                    enrich_aliases = aliases
                elif resolution_tier == 3:
                    # Pass 2 alias-to-canonical: the incoming entity's own name is
                    # a new alias for the existing entity.  Route it through
                    # _coerce_aliases (strip, redact, truncate, in-call dedupe) so
                    # add_entity_aliases receives a pre-sanitized list and the
                    # per-call sanitise loop in the store is not duplicating work.
                    enrich_aliases = _coerce_aliases([name], existing['name']) or []
                else:
                    # Alias hit in Pass 1: no enrichment
                    enrich_aliases = []

                if enrich_aliases:
                    # Enrichment is best-effort: only the entity row is
                    # committed at this point (add_mention runs after this
                    # block).  Any exception here (invariant violation,
                    # transient lock timeout, DB error) is logged at warning
                    # and skipped so that alias enrichment never causes the
                    # containing document to be rolled back or deleted.
                    try:
                        self.store.add_entity_aliases(eid, enrich_aliases, item_id)
                    except Exception as exc:  # noqa: BLE001
                        # The id and the type only: the name and the message
                        # carry document text (the message can echo aliases).
                        logger.warning(
                            'add_entity_aliases skipped for entity %r: %s',
                            eid,
                            type(exc).__name__,
                        )
            else:
                eid = created

            entity_map[name] = eid
            self.store.add_mention(item_id, eid, context=ent.get('description'))

        for rel in extraction.get('relations', []):
            src_name = rel.get('source', '').strip()
            tgt_name = rel.get('target', '').strip()
            src_id = entity_map.get(src_name)
            tgt_id = entity_map.get(tgt_name)
            if src_id and tgt_id:
                self.store.add_entity_relation(
                    source_id=src_id, target_id=tgt_id,
                    relation_type=_redact(rel.get('type', 'uses')) or 'uses',
                    description=_redact(rel.get('description')),
                    source_item_id=item_id,
                )

    async def _embed_item(
        self,
        item_id: str,
        title: str,
        summary: str | None,
        content: str | None = None,
        *,
        embed_priority: int = PRIORITY_NORMAL,
    ) -> None:
        """Generate and store embedding for an item. No-op if embedder is None.

        Includes chunk ``content`` so vector search matches body text, not just
        the title/summary -- otherwise body-only queries are unmatchable.
        Respects the global embed rate limiter (knowledge.embed_rate_limit).
        The caller selects the shared inference scheduling class per ingest.
        """
        if not self.embedder:
            return
        # Rate-limit embedding generation to prevent CPU/memory saturation.
        limiter = get_embed_rate_limiter()
        await limiter.acquire()
        # Capture the signature BEFORE the embed, and stamp the row with THAT
        # value — the same discipline _write_item_embedding already follows by
        # taking `sig` as a parameter.
        #
        # `self.embedder` is a thin wrapper whose `.model` property resolves the
        # LIVE shared singleton (InProcessEmbedder.model -> get_shared_embedder()),
        # so evaluating embedder_signature() down at the UPDATE would read
        # whichever model is current THEN, not the one that produced `vec`. A
        # model change landing in that gap would stamp an old-model vector with
        # the new signature — and because the re-embed sweep is sig-gated
        # (`embedding_sig != ?`), that row would be skipped forever rather than
        # self-healing on the next pass.
        #
        # Capturing first fails safe in the one direction that matters: if the
        # swap lands mid-embed, the vector is new but the sig is old, so the
        # sweep re-embeds it — wasteful, never wrong.
        sig = embedder_signature(self.embedder)
        loop = asyncio.get_running_loop()
        if embed_priority == PRIORITY_NORMAL:
            # Preserve the established attended-call contract for lightweight
            # embedders that do not expose scheduling; bulk is an explicit opt-in.
            embed_call = functools.partial(
                self.embedder.embed_for_item, title, summary, content
            )
        else:
            embed_call = functools.partial(
                self.embedder.embed_for_item,
                title,
                summary,
                content,
                priority=embed_priority,
            )
        vec = await loop.run_in_executor(None, embed_call)
        if vec:
            blob = floats_to_bytes(vec)
            stamped_at = datetime.now().isoformat()

            def _stamp() -> None:
                self.store.db.execute(
                    "UPDATE items SET embedding = ?, embedding_sig = ?, embedded_at = ? WHERE id = ?",
                    (blob, sig, stamped_at, item_id))
                self.store.db.commit()

            # A dropped stamp is safe in the one direction that matters: the
            # sig-gated sweep re-embeds an unstamped row, so this needs the plain
            # to_thread rather than run_to_completion.
            await asyncio.to_thread(_stamp)

    async def generate_source_summary(self, source_id: str) -> None:
        """Generate a file-level summary from chunk summaries via LLM pool. No-op if pool unavailable."""
        if not self.extractor._pool:
            return
        rows = await asyncio.to_thread(
            lambda: self.store.db.execute(
                "SELECT summary FROM items WHERE source_id = ? AND summary IS NOT NULL AND summary != '' ORDER BY chunk_index",
                (source_id,)).fetchall())
        if not rows:
            return
        chunk_summaries = "\n".join(r["summary"] for r in rows)
        # Cap input to avoid token overflow (~2000 tokens max)
        if len(chunk_summaries) > 4000:
            chunk_summaries = chunk_summaries[:4000]
        prompt = (
            "Given these section summaries from a document, produce a JSON object with:\n"
            '- "topic": a single sentence (max 30 words) describing the document\n'
            '- "themes": an array of 3-5 short theme tags\n\n'
            f"Sections:\n{chunk_summaries}\n\n"
            "Respond with ONLY the JSON object, no markdown."
        )
        try:
            response = await self.extractor._pool.send(prompt, timeout=30.0)
            data = _extract_json_of_type(response, dict, prefer=_summary_shaped)
            # The shape check guards the WRITE, not just the preference: the
            # scanner falls back to the first dict when nothing is
            # payload-shaped (e.g. a bare "{}" echo), and storing that would
            # overwrite an existing summary with empty values.
            if isinstance(data, dict) and _summary_shaped(data):
                topic = _redact(data.get("topic", ""))
                themes = json.dumps([r for t in data.get("themes", [])[:5] if (r := _redact(t))])

                def _store_summary() -> None:
                    self.store.db.execute(
                        "UPDATE sources SET summary_topic = ?, summary_themes = ? WHERE id = ?",
                        (topic, themes, source_id))
                    self.store.db.commit()

                await asyncio.to_thread(_store_summary)
            else:
                # The reply is never logged: it is model output over document text.
                logger.warning(
                    "Source summary for source_id=%s got %s reply; the source keeps "
                    "no topic or themes", source_id,
                    "an empty" if not (response or "").strip() else "an unusable")
        except Exception as exc:
            # The type only: the message can echo the prompt, which carries the
            # document's section summaries.
            logger.warning("Source summary generation failed for source_id=%s: %s",
                           source_id, type(exc).__name__)


# This module is the facade of the ingestion owners and keeps the pipeline itself:
# IngestionPipeline, the ingestion gate and its hand-off context, the embed rate limiter,
# the cancellation-safe worker hop and the helpers the pipeline reads. Every other name is
# reached through it as ``kiro_crew.knowledge.ingestion.<name>``: a read is served by the
# owner that binds the name, and a write -- ``monkeypatch.setattr``, ``mock.patch`` --
# reaches every module holding it (:mod:`kiro_crew._facade_mirror`). Owners never import
# this module. New work goes to the owner of its responsibility:
#
#   ``ingestion_budget`` -- the explicit-import chunk budget and its refusal.
#   ``ingestion_rebuild`` -- the corpus re-embed sweep and its single-flight job row.
#   ``ingestion_jobs`` -- source-ingest job rows: the startup sweep, a completed row's error.
#
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.knowledge.ingestion_budget",
    "kiro_crew.knowledge.ingestion_rebuild",
    "kiro_crew.knowledge.ingestion_jobs",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.knowledge.ingestion_budget import (  # noqa: F401
        _IMPORT_CHUNK_BUDGET_WINDOW_SECS,
        ImportChunkBudgetError,
    )
    from kiro_crew.knowledge.ingestion_jobs import (  # noqa: F401
        EXTRACTION_INCOMPLETE_PREFIX,
        INTERRUPTED_JOB_ERROR,
        reclaim_interrupted_ingest_jobs,
    )
    from kiro_crew.knowledge.ingestion_rebuild import (  # noqa: F401
        _REBUILD_BATCH_SIZE,
        _REBUILD_STALE_AFTER,
        _REEMBED_RETRY_BACKOFF,
        _commit_rebuild_progress,
        _embed_row_paced,
        _fetch_rebuild_page,
        _heartbeat_rebuild_job,
        _init_rebuild_total,
        _select_active_rebuild_job,
        _stamp_embed_attempt,
        _utc_instant,
        _write_item_embedding,
        count_stale_items,
        rebuild_embeddings,
        start_rebuild_job,
    )

if TYPE_CHECKING:  # names it serves from outside the family, from their homes
    from datetime import timedelta, timezone  # noqa: F401

    from kiro_crew.embeddings import (  # noqa: F401
        PRIORITY_BULK,
        bulk_pace_delay,
    )
    from kiro_crew.knowledge.chunker import (  # noqa: F401
        MAX_CHUNKS_PER_FILE,
    )
