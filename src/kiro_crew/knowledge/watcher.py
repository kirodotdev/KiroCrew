"""Source watcher -- polls registered local_file sources for changes."""

import asyncio
import hashlib
import json
import logging
import os
from datetime import datetime
from pathlib import Path

from kiro_crew.config.fields import field_default
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.memory_sections import KnowledgeConfig
from kiro_crew.config.service_sections import (
    ON_BATTERY_NORMAL,
    ON_BATTERY_PAUSED,
    normalize_on_battery,
)
from kiro_crew.embeddings import PRIORITY_BULK
from kiro_crew.platform_compat import POWER_BATTERY, power_source
from kiro_crew.security import is_sensitive_path
from kiro_crew.sel import sel

from .dedup import SCHEDULED_FUZZY_BUCKET_CAP, dedup_sweep
from .embedder import embedder_signature
from .extractor import _is_harness_refusal
from .folder_watcher import FolderWatcher, folder_chunk_budget
from .ingestion import (
    FileTooLargeError,
    IngestionPipeline,
    count_stale_items,
    rebuild_embeddings,
    start_rebuild_job,
)
from .readers import open_shared
from .store import KnowledgeStore

logger = logging.getLogger(__name__)

FOLDER_SOURCE_TYPES = {"local_folder", "obsidian_vault"}

# sync_status values the sweep leaves alone, for folders and single files alike:
# the owner paused the source, or has not confirmed it yet.
_UNSWEPT_STATUSES = ("paused", "pending_confirmation")

# Stale-item count at which the watcher's self-heal rebuild logs a prominent
# warning before starting: a count this large usually means an embedder
# signature change invalidated the whole corpus, and the ensuing full re-embed
# can run for a long time on a big knowledge base.
_LARGE_REBUILD_WARN_THRESHOLD = 1000
# Sweeps the stale-embedding count waits for its covering index before falling
# back to a full-table count (the post-bind build normally makes it at boot).
_EMBED_INDEX_GRACE_SWEEPS = 3

# power.on_battery = reduced: a quarter of the sweep's chunk budget, never below
# the floor, so a small configured budget still makes progress on battery.
BATTERY_REDUCED_DIVISOR = 4
BATTERY_REDUCED_FLOOR_CHUNKS = 10


class KnowledgeWatcher:
    """Polls registered local_file sources for file changes and re-ingests."""

    def __init__(self, store: KnowledgeStore, pipeline: IngestionPipeline,
                 interval: int = 300):
        self.store = store
        self.pipeline = pipeline
        self.interval = interval
        self._stop_event = asyncio.Event()
        self._folder_watcher = FolderWatcher(store, pipeline)
        self._reembed_task: asyncio.Task | None = None
        # Sweeps completed, for the dedup cadence.
        self._sweep_count = 0
        # False until a scheduled dedup pass has actually applied deletes; the
        # first scheduled pass previews instead.
        self._dedup_applied_once = False
        # Self-heal sweeps that found the stale-count index missing.
        self._embed_index_missing_sweeps = 0
        self._embed_index_missing_warned = False

    async def start(self):
        logger.info("Source watcher started: interval=%ds", self.interval)
        while not self._stop_event.is_set():
            try:
                await self._scan()
            except Exception:
                logger.exception("Source watcher scan failed")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    async def stop(self):
        self._stop_event.set()
        # The self-heal re-embed runs as a detached task that can embed a whole
        # corpus "for a while on a large knowledge base". Without cancelling it
        # here, a stop() -- the reconfigure path drops this watcher for a new one
        # (dashboard.handlers.knowledge_lifecycle) -- leaves it running orphaned,
        # holding the bulk pool and the db write lock, and a fresh watcher's
        # rebuild then contends with it. _run_reembed_job already handles the
        # cancel (it finalizes the job row so the single-flight guard frees),
        # so await it to let that finalize land.
        task = self._reembed_task
        self._reembed_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        logger.info("Source watcher stopped")

    async def _store_rows(self, sql: str, params: tuple = ()) -> list:
        """Run a sweep query off the event loop.

        The sweep is a background coroutine on the gateway's loop, and sqlite
        reads are synchronous: a contended database can hold one for as long as
        ``busy_timeout``, stalling every other task on the loop. ``KnowledgeStore``
        keeps a connection per THREAD, so a worker thread gets its own rather
        than sharing the loop's -- the same reason the sweep's writes hop out
        too. Rows come back detached, so the caller uses them normally.
        """
        return await asyncio.to_thread(
            lambda: self.store.db.execute(sql, params).fetchall())

    async def _remove_auto_registered_folders(self) -> None:
        """Remove the folders an older Kiro Crew added itself that nobody touched.

        On the sweep rather than at store open, so the write lock it takes never
        sits on the startup path. The store's maintenance window and the deletes
        both run on the worker thread, never on the loop; with nothing to remove,
        the pass is the window plus one read of the walking sources at
        ``pending_confirmation``. One audit line per removed source, beside the
        scan funnel's ``knowledge.source.scan_denied``, written on the worker
        thread right after that source's delete commits.
        """
        def audit(source: dict) -> None:
            logger.info(
                "Removed knowledge source %s (%s, %d items): an older Kiro Crew "
                "registered it by itself and nobody confirmed it",
                source["id"], source["uri"], source["items"],
            )
            sel().log_tool_invocation(
                session_key="watcher", agent="folder-watcher",
                tool_name="knowledge.source.auto_registered_removed",
                outcome="success",
                resources=f"source_id={source['id']} items={source['items']}",
            )

        await asyncio.to_thread(self.store.remove_auto_registered_folders, audit)

    async def _scan(self):
        """Check all watched sources for changes."""
        try:
            await self._remove_auto_registered_folders()
        except Exception:
            # Never blocks the sweep; the next sweep runs the pass again.
            logger.exception("Removing auto-registered knowledge folders failed")
        # Global sweep budget: caps total extraction calls across ALL sources in
        # one sweep. Read live so the knob takes effect without a restart.
        sweep_budget = self._sweep_chunk_budget()
        # power.on_battery may shrink that budget, or skip the sweep, while this
        # machine runs on battery. Decided ONCE per sweep and latched, so
        # unplugging midway never aborts work in flight. Only the sweep is
        # gated: an explicit add ingests through its own path, never this one,
        # though the rest of a folder past its first paced batch arrives here.
        battery_budget = self._battery_budget(sweep_budget)
        if battery_budget is None:
            logger.info(
                "On battery and power.on_battery=%s; skipping this sweep "
                "(sources resume on the first sweep back on mains)", ON_BATTERY_PAUSED,
            )
            return
        if battery_budget != sweep_budget:
            logger.info(
                "On battery; sweep chunk budget reduced %d -> %d", sweep_budget, battery_budget,
            )
        sweep_budget = battery_budget
        sweep_chunks_used = 0
        sweep_started = datetime.now().isoformat()

        def _attempt_order_key(row) -> tuple:
            # ``sweep_attempted_at`` lives in the properties JSON, which
            # ``store.import_bundle`` accepts verbatim from external content —
            # so its type is untrusted. A non-string value degrades to the
            # ``last_synced`` fallback (a typed TEXT column) rather than
            # poisoning the mixed-type sort and crashing the whole sweep.
            stamped = self._parse_props(row["properties"]).get("sweep_attempted_at")
            if not isinstance(stamped, str):
                stamped = None
            key = stamped or row["last_synced"] or ""
            # A key later than this sweep (an imported bundle's clock, or any
            # string sorting past a timestamp) counts as never attempted: it
            # would otherwise sort behind every local stamp, and a row that is
            # never served is never re-stamped.
            if not isinstance(key, str) or key > sweep_started:
                key = ""
            return (key, row["id"])

        async def _scan_folder_sources() -> None:
            nonlocal sweep_chunks_used

            # Folder sources (local_folder, obsidian_vault), least-recently-
            # ATTEMPTED first, by the single-file loop's order key: the loop
            # stops once the shared budget is spent, so a busy folder served
            # first on every sweep would starve the folders behind it. A folder
            # is stamped only when its scan charged chunks, one that then
            # reported an error included. An idle scan, or one that raised
            # before charging, starves no one and is not stamped: stamping it
            # would rewrite its sources row (and move ``updated_at``, which
            # orders the sources list) on every sweep.
            folder_rows = await self._store_rows(
                "SELECT id, uri, source_type, properties, sync_status, last_synced "
                "FROM sources WHERE source_type IN ({})".format(
                    ",".join("?" for _ in FOLDER_SOURCE_TYPES)
                ),
                tuple(FOLDER_SOURCE_TYPES),
            )
            folder_rows = sorted(folder_rows, key=_attempt_order_key)
            for row in folder_rows:
                # Global budget exhausted — defer remaining sources to next sweep.
                if sweep_budget and sweep_chunks_used >= sweep_budget:
                    logger.info(
                        "Sweep chunk budget exhausted (%d/%d); deferring %s to next sweep",
                        sweep_chunks_used, sweep_budget, row["uri"],
                    )
                    break
                try:
                    source = dict(row)
                    props = self._parse_props(source.get("properties"))
                    # Read from the sync_status COLUMN, the single source of truth
                    # the dashboard and SyncScheduler also read. Reading a copy
                    # inside the properties JSON instead would let a pause recorded
                    # only in the column keep walking and delete-reconciling the
                    # whole folder every sweep.
                    if source.get("sync_status") in _UNSWEPT_STATUSES:
                        continue
                    # Every folder source is one the user added by hand, and it is
                    # paced: the whole folder still arrives -- newest files first,
                    # the rest on later sweeps -- so pointing the Library at a
                    # source repo cannot spend the whole bill before anyone can
                    # look at it.
                    budget = folder_chunk_budget(props)

                    # Apply global budget as an additional cap on the per-source budget.
                    if sweep_budget:
                        remaining = sweep_budget - sweep_chunks_used
                        if budget is None:
                            budget = remaining
                        else:
                            budget = min(budget, remaining)

                    charged = 0
                    try:
                        stats = await self._folder_watcher.scan_source(
                            source,
                            chunk_budget=budget,
                            embed_priority=PRIORITY_BULK,
                        )
                        charged = stats.get("chunks_ingested", 0)
                        # Charged before the stamp, whose write can raise on a
                        # locked database, so a spent scan is never left uncharged.
                        sweep_chunks_used += charged
                    finally:
                        if charged:
                            await self._stamp_attempt(source["id"])
                    if stats.get("error"):
                        logger.warning("Folder scan error for %s: %s", source["uri"], stats["error"])
                    elif any(stats.get(k, 0) for k in ("new", "changed", "deleted")):
                        logger.info(
                            "Folder scan %s: +%d ~%d -%d",
                            source["uri"],
                            stats.get("new", 0),
                            stats.get("changed", 0),
                            stats.get("deleted", 0),
                        )
                except Exception:
                    logger.exception("Error scanning folder source %s", row["uri"])

        async def _scan_single_file_sources() -> None:
            nonlocal sweep_chunks_used

            # Single-file sources (local_file), least-recently-ATTEMPTED first.
            # Every served row — committed, deduped, oversized, or failed — stamps
            # ``sweep_attempted_at`` into its properties, so it rotates to the
            # back of the next sweep and rows still waiting rise toward the front:
            # under sustained budget contention the sweep makes progress across
            # ALL sources, and a persistently failing row cannot hold the front
            # spot and starve the rest — its retry comes around once per rotation.
            # ``last_synced`` is the fallback key for rows this ordering has never
            # served; an empty key (never attempted, never synced) sorts first,
            # which is also the right priority. No new cursor state or schema —
            # both keys are ISO timestamps the sweep already maintains.
            rows = await self._store_rows(
                "SELECT id, uri, properties, sync_status, last_synced FROM sources "
                "WHERE source_type = 'local_file'"
            )
            rows = sorted(rows, key=_attempt_order_key)

            deferred = 0
            harness_refused = False
            for row in rows:
                try:
                    # The folder loop's gate, on the same column. First, so the
                    # file of a paused or unconfirmed source is not even stat-ed
                    # and a pause is not replaced by the 'missing' marker below.
                    if row["sync_status"] in _UNSWEPT_STATUSES:
                        continue
                    uri = row["uri"]
                    if not uri or uri.startswith(("upload://", "code://", "http://", "https://")):
                        continue
                    if is_sensitive_path(uri):
                        logger.warning("Skipping sensitive path: %s", uri)
                        continue
                    # The file can sit on a slow or network disk, so its stats
                    # run in a worker thread, not on the event loop.
                    if not await asyncio.to_thread(Path(uri).exists):
                        # Mark missing in the COLUMN. Writing it into the properties
                        # JSON instead left the row's visible state stale -- the
                        # Library renders the column, so a file that had vanished
                        # went on showing 'synced'. ``if_sync_status`` because the
                        # value under test came from the snapshot at the top of the
                        # sweep: a row a manual sync has moved since is left alone
                        # and re-examined next sweep.
                        if row["sync_status"] != "missing":
                            await asyncio.to_thread(
                                self.store.update_source, row["id"],
                                sync_status="missing", if_sync_status=row["sync_status"])
                        continue

                    # Global budget exhausted — defer this source's read and ingest
                    # to the next sweep. Deliberately BELOW the existence check and
                    # a ``continue`` rather than the folder loop's ``break``, so the
                    # zero-cost 'missing' marker above still lands for every row
                    # even on a sweep whose folder sources spent the whole budget.
                    # Deferral leaves the row's mtime/content_hash bookkeeping
                    # untouched, so the next sweep sees it as changed and resumes
                    # from it. This gate is what bounds the loop: without it a
                    # library with many changed local_file sources re-ingests all
                    # of them in one unpaced burst -- the burst the sweep budget
                    # exists to spread. A harness refusal defers the rest the same
                    # way: no file can be extracted until the harness is fixed.
                    if harness_refused or (sweep_budget and sweep_chunks_used >= sweep_budget):
                        deferred += 1
                        continue

                    mtime = (await asyncio.to_thread(os.stat, uri)).st_mtime
                    props = self._parse_props(row["properties"])
                    stored_mtime = props.get("mtime", 0)
                    # A row that reads 'missing' has been away, and the mtime gate
                    # cannot speak for it: a restore preserving the archived mtime
                    # (cp -p, rsync -t, tar -x) puts different content on disk under
                    # an mtime that never advanced, so the gate reports 'unchanged'
                    # about a file it has not read. Deletion is exactly the event
                    # that breaks the mtime heuristic, so read the content instead.
                    if mtime != stored_mtime or row["sync_status"] == "missing":
                        # The gate is held from the hash hop through the pipeline
                        # call: those awaits are where an itemless row with a
                        # terminal status ('missing', or 'error' from an earlier
                        # attempt) is otherwise reclaimable by the orphan sweep,
                        # and the hold is what makes the sweep wait instead.
                        async with self.pipeline.ingestion_in_flight():
                            # The row came from the snapshot at the top of the
                            # sweep, read outside the hold; the orphan sweep can
                            # take it in between. Re-read it under the hold and
                            # leave a row that is gone alone, so the ingest below
                            # cannot re-create items for a deleted source. A row
                            # paused since the snapshot is left alone the same way.
                            current = await self._store_rows(
                                "SELECT sync_status, properties FROM sources WHERE id = ?",
                                (row["id"],),
                            )
                            if not current:
                                logger.info("Source %s removed before its sync; skipping", row["id"])
                                continue
                            if current[0]["sync_status"] in _UNSWEPT_STATUSES:
                                continue
                            # An add or a Sync is reading this file right now. The
                            # next sweep checks the row against what that stored.
                            if current[0]["sync_status"] == "syncing":
                                continue
                            props = self._parse_props(current[0]["properties"])
                            # Check content hash to avoid re-ingesting touched-but-unchanged files
                            content_hash = await asyncio.get_running_loop().run_in_executor(
                                None, self._hash_file, Path(uri)
                            )
                            if content_hash != props.get("content_hash"):
                                logger.info("Source changed: %s", uri)
                                # Three callbacks the pipeline already offers, so no
                                # signature change and no blocking get_job_status
                                # read-back on the event loop:
                                #
                                # * ``on_progress`` reports the attempted chunk total
                                #   once extraction is running -- extract_batch has
                                #   spent one LLM call per chunk by then, so THAT is
                                #   the number the sweep budget meters ("caps total
                                #   extraction calls"). Charging only committed chunks
                                #   would let a post-extraction partial failure spend
                                #   the calls while charging nothing.
                                # * ``on_committed`` fires inside the finalize hop,
                                #   only on the branch that committed the whole group
                                #   -- the same latch FolderWatcher detects rollbacks
                                #   with.
                                # * ``on_duplicate`` fires when the pre-ingest gate
                                #   refuses byte-identical content: a terminal success
                                #   for bookkeeping, though nothing new was written.
                                committed: list[str] | None = None
                                refused = False
                                attempted_chunks = 0

                                def _record_committed(ids: list[str]) -> None:
                                    nonlocal committed
                                    committed = list(ids)

                                def _record_refused(_text_hash: str) -> None:
                                    nonlocal refused
                                    refused = True

                                def _note_extraction(phase: str, done: int, total: int) -> None:
                                    nonlocal attempted_chunks
                                    if phase == "extracting":
                                        attempted_chunks = int(total)

                                try:
                                    await self.pipeline.ingest_file(
                                        uri,
                                        source_id=row["id"],
                                        namespace=props.get("namespace", "default"),
                                        embed_priority=PRIORITY_BULK,
                                        on_progress=_note_extraction,
                                        on_committed=_record_committed,
                                        on_duplicate=_record_refused,
                                        count_toward_import_budget=False,
                                        keep_edited_group=True,
                                    )
                                except FileTooLargeError:
                                    # Warning already logged by the pipeline (names the file
                                    # and the config key). Mark the source errored and skip
                                    # persisting mtime/hash so the file is re-evaluated on
                                    # a later scan -- raising knowledge.max_ingest_file_mb
                                    # (config is read live) then recovers it automatically.
                                    # Stamped as an attempt below, so the oversized row
                                    # rotates to the back instead of being re-hashed at
                                    # the front of every sweep. ``if_sync_status``
                                    # because the size guard writes no status of its
                                    # own: a row paused while its file was hashed
                                    # keeps the pause.
                                    await asyncio.to_thread(
                                        self.store.update_source, row["id"],
                                        sync_status="error",
                                        if_sync_status=current[0]["sync_status"])
                                    await self._stamp_attempt(row["id"])
                                    continue
                                except Exception:
                                    # Stamp the attempt even when the pipeline raises:
                                    # the charge in the finally below is real spend,
                                    # and an unstamped row would keep the front of the
                                    # rotation while consuming budget -- exactly the
                                    # starvation the ordering exists to prevent. The
                                    # row-level handler logs the error.
                                    await self._stamp_attempt(row["id"])
                                    raise
                                finally:
                                    # Charge the attempted extraction count against the
                                    # global sweep budget whatever the commit outcome,
                                    # so both loops draw from one counter and a failed
                                    # finalize cannot make its spend invisible. Runs on
                                    # the FileTooLargeError path too, where it is zero
                                    # (the size guard fires before chunking).
                                    sweep_chunks_used += attempted_chunks
                                if committed is None and not refused:
                                    # The pipeline rolled back a partial ingest -- it
                                    # invokes on_committed only on the fully-committed
                                    # branch -- and its finalize already marked the
                                    # source 'error'. Leave mtime/content_hash
                                    # unrecorded so a later sweep retries, but stamp
                                    # the attempt: the retry waits its turn behind the
                                    # rows still queued, so a persistently failing row
                                    # is bounded to one served slot per rotation and
                                    # cannot starve the sources behind it.
                                    await self._stamp_attempt(row["id"])
                                    continue
                            # Merged against the current row inside one worker hop,
                            # never persisted from this sweep's snapshot: a concurrent
                            # writer (manual sync, ingest finalize) may have committed
                            # fresh properties while the ingest ran, and a whole-blob
                            # write of the snapshot would silently clobber them.
                            await self._merge_source_props(row["id"], {
                                "mtime": mtime,
                                "content_hash": content_hash,
                                "sweep_attempted_at": datetime.now().isoformat(),
                            })
                    if row["sync_status"] == "missing":
                        # The file is back, so the marker has to come off, and the
                        # CAS on 'missing' is what decides whether this write is the
                        # one to do it. An ingestion that ran has already written the
                        # column -- 'synced' when it stored the document, 'error' on
                        # a partial write -- and moves the row off 'missing', so this
                        # no-ops. It fires for the outcome that writes NO status: the
                        # duplicate gate, which refuses the write because a holder
                        # already holds this exact document (verified under its write
                        # lock) and deletes this source's superseded items. Without
                        # this the marker would sit on a file that is present and
                        # accounted for. Deliberately LAST, after the read: claiming
                        # 'synced' before reading the file would leave that claim
                        # standing if the read then failed -- a failed ingest raises,
                        # so control never reaches here.
                        await asyncio.to_thread(
                            self.store.update_source, row["id"],
                            sync_status="synced", if_sync_status="missing")
                except Exception as exc:
                    if _is_harness_refusal(exc):
                        # The refusal says nothing about the file: one warning for the
                        # sweep, and the rows after this one wait for the next one.
                        harness_refused = True
                        logger.warning(
                            "Knowledge extraction refused for %s; the remaining single-file "
                            "sources wait for the next sweep: %s", row["uri"] or row["id"], exc,
                        )
                        continue
                    # sqlite3.Row has no .get(): the previous spelling raised
                    # AttributeError from inside the handler, which replaced the real
                    # error with a confusing one AND escaped the loop, abandoning
                    # every source after this one for the rest of the sweep.
                    logger.exception("Error checking source %s", row["uri"] or row["id"])
            if deferred and not harness_refused:
                logger.info(
                    "Sweep chunk budget exhausted (%d/%d); deferred %d local_file "
                    "source(s) to next sweep", sweep_chunks_used, sweep_budget, deferred,
                )

        # Alternate which population spends the shared budget first, on the
        # sweep counter's parity. Folders and single files draw from one
        # counter, so whichever runs first can exhaust it; a fixed order would
        # let sustained folder churn (a folder source pointed at an
        # actively-changing repo, the exact case folder pacing exists for)
        # defer every local_file row on every sweep, with no recovery until
        # the churn subsides. Alternation gives each population first claim
        # on the full budget every other sweep, so sustained pressure from
        # one side delays the other by at most one sweep, never permanently.
        # Ordering is the only thing that changes: each loop's own charging,
        # per-source caps, and deferral bookkeeping are identical either way.
        if self._sweep_count % 2:
            await _scan_single_file_sources()
            await _scan_folder_sources()
        else:
            await _scan_folder_sources()
            await _scan_single_file_sources()

        # After file-level reconciliation, self-heal vectors left stale by an
        # embedding-setup change (model/budget) -- the file gates above never fire
        # for unchanged files, so this is the only path that catches a sig change.
        await self._maybe_reembed_stale()
        self._sweep_count += 1
        await self._maybe_dedup_sweep()

    async def _merge_source_props(self, source_id: str, updates: dict) -> None:
        """Merge the named keys into the source's properties, in ONE worker hop.

        ``update_source`` replaces the whole properties blob, so persisting a
        dict snapshot taken earlier in the sweep would silently clobber
        whatever a concurrent writer (a manual sync, an ingest finalize)
        committed to the same source since the snapshot — and the window
        spans a full ingest attempt.

        Reading the current row is not enough on its own: a read and a write on
        an autocommit connection are two statements, so a writer that read the
        older blob can still land last and erase these keys.
        ``merge_source_properties`` does both under one ``BEGIN IMMEDIATE``, so
        the database serializes this against the dashboard's pause/resume
        handlers, which take the same path. A row deleted concurrently returns
        None and nothing is stamped.
        """
        await asyncio.to_thread(
            self.store.merge_source_properties, source_id, set_keys=updates)

    async def _stamp_attempt(self, source_id: str) -> None:
        """Persist the attempt timestamp that rotates a served row to the back.

        Written WITHOUT mtime/content_hash, so the row still reads as changed
        and is retried -- just behind every row that has waited longer. This is
        what keeps a persistently failing source from holding the front of the
        sweep order while its charged attempts consume the budget. Merged
        against the current row (never a snapshot), so only this key changes.
        """
        await self._merge_source_props(
            source_id, {"sweep_attempted_at": datetime.now().isoformat()})

    @staticmethod
    def _sweep_chunk_budget() -> int:
        """Global cap on chunks across ALL sources in one sweep.

        Read per sweep so the value is live. 0 disables the bound.
        """
        try:
            return max(0, int(KiroCrewConfig.load().knowledge.sweep_chunk_budget))
        except Exception:
            logger.debug("Could not read sweep_chunk_budget", exc_info=True)
            return 0

    @staticmethod
    def _on_battery_mode() -> str:
        """``power.on_battery``, read per sweep so the setting is live."""
        try:
            return normalize_on_battery(KiroCrewConfig.load().power.on_battery)
        except Exception:
            logger.debug("Could not read power.on_battery", exc_info=True)
            return ON_BATTERY_NORMAL

    @classmethod
    def _battery_budget(cls, sweep_budget: int) -> int | None:
        """The chunk budget this sweep may spend, or ``None`` to skip it.

        *sweep_budget* comes back unchanged unless the mode throttles AND the
        host reports battery: an unknown power source counts as mains (see
        ``platform_compat.power_source``). Under ``reduced`` an unbounded sweep
        (``0``) is bounded by a quarter of the default budget, since 0 means "no
        ceiling" and carrying it through would make ``reduced`` a no-op.
        """
        mode = cls._on_battery_mode()
        if mode == ON_BATTERY_NORMAL or power_source() != POWER_BATTERY:
            return sweep_budget
        if mode == ON_BATTERY_PAUSED:
            return None
        base = sweep_budget or field_default(KnowledgeConfig, "sweep_chunk_budget")
        reduced = max(BATTERY_REDUCED_FLOOR_CHUNKS, base // BATTERY_REDUCED_DIVISOR)
        # The floor never raises a budget the user set below it.
        return min(reduced, sweep_budget) if sweep_budget else reduced

    async def _maybe_dedup_sweep(self) -> None:
        """Collapse duplicate documents on a cadence.

        The per-ingest ``dedup_document`` call is O(n) against the just-written
        document, and the pre-ingest hash gate refuses byte-identical writes --
        but neither catches a NEAR-duplicate (the same document edited slightly
        between two sources) nor a duplicate that predates them. Only a full
        sweep does, which is why one runs here rather than only from the CLI and
        the MCP tool.

        The FIRST sweep in a process is a dry run that only logs what it would
        collapse. A scheduled sweep differs in kind from a human-invoked one, not
        just in frequency: it deletes unattended, and on an existing Library the
        first pass is the one with a backlog to work through. A logged preview
        makes that pass observable before anything is deleted, and costs one
        sweep's delay.

        Gated on ``knowledge.dedup_every_n_sweeps`` (0 disables). Contained: a
        dedup failure must not stop the next sweep from scanning.
        """
        try:
            every = max(0, int(KiroCrewConfig.load().knowledge.dedup_every_n_sweeps))
        except Exception:
            logger.debug("Could not read dedup_every_n_sweeps", exc_info=True)
            return
        if not every or self._sweep_count % every:
            return
        preview = not self._dedup_applied_once
        try:
            # Full O(n^2) corpus pass that can merge entities and rebuild the
            # graph -- never on the event loop.
            # An UNATTENDED pass applies only exact-content matches. A collapse
            # deletes the loser's copy, so a wrong fuzzy match (same filename,
            # cosine over the threshold, different facts -- two weekly reports)
            # would silently cost a document its unique text with nobody watching.
            # Exact-hash duplicates are the case automatic registration actually
            # creates (one file in a repo and its worktree), and those are facts,
            # not judgements. Fuzzy candidates are still found and reported, for
            # the user to apply deliberately via the CLI or the dedup tool.
            results = await asyncio.to_thread(
                dedup_sweep, self.store, apply=not preview, certain_only=True,
                max_fuzzy_bucket=SCHEDULED_FUZZY_BUCKET_CAP)
        except Exception:
            logger.warning("Scheduled knowledge dedup sweep failed", exc_info=True)
            return
        if preview:
            self._dedup_applied_once = True
            if results:
                logger.warning(
                    "Scheduled knowledge dedup (first pass, PREVIEW ONLY -- nothing "
                    "deleted) found %d duplicate document(s); the next scheduled pass "
                    "will collapse them: %s",
                    len(results),
                    # Repr: a stored file name can carry terminal control codes.
                    ", ".join(f"{r['loser']!r} -> {r['winner']!r} [{r['reason']}]"
                              for r in results[:20]))
            return
        if results:
            logger.info("Scheduled knowledge dedup collapsed %d duplicate document(s)",
                        len(results))

    async def _maybe_reembed_stale(self) -> None:
        """Trigger a background sig-gated rebuild when items have a stale embedding sig.

        Single-flight: skips if a rebuild job is already processing or our own
        prior re-embed task is still running. The rebuild runs as a detached task
        (not awaited) so file-change detection isn't blocked for its duration; it
        shares the dashboard's ingestion_jobs progress row so the UI sees it too.
        """
        embedder = getattr(self.pipeline, "embedder", None)
        if not embedder:
            return
        # Strict residency check: a bulk self-heal never waits for a model load,
        # so a loadable-but-unloaded model must not start one.
        resident = getattr(embedder, "model_resident_async", None)
        if not await (resident() if callable(resident) else embedder.is_available_async()):
            return
        if self._reembed_task and not self._reembed_task.done():
            return
        sig = embedder_signature(embedder)
        # Stale count excludes items in retry backoff (recently-failed) so a
        # perpetually-failing item can't drive a fresh rebuild every scan.
        # OFFLOADED: this COUNT(*) scans the items table (no index on
        # embedding_sig); on a large KB under WAL contention from a concurrent
        # embedder it can stall for tens of seconds, and an inline call would
        # block the event loop past the loop-watchdog threshold and crash-loop
        # the gateway (observed on a ~1.3GB KB after an embedder-sig change).
        # Only from the covering index. Until the post-bind build has made it
        # (the first boot after an upgrade) the count would read every item row,
        # the read that slowed memory preparation at boot; a later sweep has it.
        # If the build failed, the index never comes: after a few sweeps, warn
        # once and count from the table so stale vectors still get re-embedded.
        if not await asyncio.to_thread(self.store.has_embed_state_index):
            self._embed_index_missing_sweeps += 1
            if self._embed_index_missing_sweeps <= _EMBED_INDEX_GRACE_SWEEPS:
                return
            if not self._embed_index_missing_warned:
                self._embed_index_missing_warned = True
                logger.warning(
                    "Watcher self-heal: knowledge index idx_items_embed_state is "
                    "missing; counting stale embeddings from the full table"
                )
        stale = await asyncio.to_thread(count_stale_items, self.store, sig)
        if not stale:
            return
        # Atomically claim the single-flight slot (sweeps crashed leftovers, guards
        # against racing the dashboard trigger). None -> a rebuild is already running.
        # Offloaded: the BEGIN IMMEDIATE write-lock acquisition (busy_timeout up to
        # 10s) must not block the event loop this coroutine runs on.
        job_id = await asyncio.to_thread(start_rebuild_job, self.store)
        if job_id is None:
            return
        # Logged only once the slot is claimed: a pass that finds a rebuild still
        # in flight (one a restart cut off, whose row is inside the staleness
        # window) starts nothing, and a warning there reads as a second rebuild.
        # The count is items with no vector at all as well as items from another
        # embedding setup, so the line names both.
        if stale >= _LARGE_REBUILD_WARN_THRESHOLD:
            logger.warning(
                "Watcher self-heal: re-embedding %d items whose vector is missing or "
                "from another embedding setup (rebuild job %s). This may take a while "
                "on a large knowledge base.", stale, job_id,
            )
        else:
            logger.info(
                "Watcher self-heal: %d items with stale embedding sig, rebuild job %s",
                stale, job_id,
            )
        self._reembed_task = asyncio.create_task(self._run_reembed_job(embedder, job_id))

    async def _run_reembed_job(self, embedder, job_id: str) -> None:
        try:
            # Paced (the default) on purpose: nobody is waiting on a self-heal
            # sweep, so it embeds at the bulk scheduling class on the reduced
            # thread pool and idles between rows instead of pinning cores for
            # the whole corpus. The dashboard-triggered rebuild, which a human
            # watches, is the path that opts out with pace=False.
            processed = await rebuild_embeddings(self.store, embedder, job_id=job_id)
            # OFFLOADED: single-row write, but a commit can block up to the
            # busy_timeout behind a concurrent writer — keep it off the loop.
            await asyncio.to_thread(self._finalize_reembed_job, job_id, processed)
            sel().log_tool_invocation(
                session_key="watcher",
                agent="knowledge-watcher",
                tool_name="knowledge.batch_embed",
                outcome="completed",
                resources=str({"count": processed, "rebuild": True, "source": "self_heal"}),
            )
        except BaseException as exc:
            # CancelledError is a BaseException in 3.8+; finalize the row so the
            # single-flight guard can't be permanently blocked, then re-raise it.
            is_cancel = isinstance(exc, asyncio.CancelledError)
            status = "cancelled" if is_cancel else "failed"
            if is_cancel:
                logger.debug("Watcher self-heal rebuild %s cancelled", job_id)
            else:
                logger.exception("Watcher self-heal rebuild %s failed", job_id)
            # Best-effort finalize: if this UPDATE itself raises (e.g. db locked while
            # cancelling), it must not replace the CancelledError -- asyncio shutdown
            # has to see the cancel, so guard the SQL and re-raise unconditionally.
            # Deliberately NOT offloaded: awaiting to_thread inside a CancelledError
            # handler can be re-cancelled before the write lands, breaking the
            # single-flight finalize guarantee; a single-row best-effort write is
            # an acceptable inline cost on this error path.
            try:
                self.store.db.execute(  # on-loop-io-ok: best-effort finalize in a cancel handler, see comment above
                    "UPDATE ingestion_jobs SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                    (status, str(exc), datetime.now().isoformat(), job_id),
                )
                self.store.db.commit()  # on-loop-io-ok: commits the finalize above, same cancel-handler constraint
                sel().log_tool_invocation(
                    session_key="watcher",
                    agent="knowledge-watcher",
                    tool_name="knowledge.batch_embed",
                    outcome=status,
                    resources=str({"rebuild": True, "source": "self_heal"}),
                    error=str(exc),
                )
            except Exception:
                logger.exception(
                    "Watcher self-heal: best-effort finalize of %s also failed", job_id
                )
            if is_cancel:
                raise

    def _finalize_reembed_job(self, job_id: str, processed: int) -> None:
        """Mark a self-heal rebuild job completed (runs on a worker thread).

        ``store.db`` is a per-thread connection, so the write and its commit stay
        on this thread's own connection.
        """
        self.store.db.execute(
            "UPDATE ingestion_jobs SET status = 'completed', items_processed = ?, "
            "updated_at = ? WHERE id = ?",
            (processed, datetime.now().isoformat(), job_id),
        )
        self.store.db.commit()

    @staticmethod
    def _parse_props(raw) -> dict:
        """The source's properties as a dict, whatever shape is stored.

        Always a dict: a legacy row can hold a JSON value that parses to a
        non-dict (``"[]"``, a string, a number), and callers chain ``.get``
        straight onto the result — inside the sweep's sort key that raise
        aborts the entire sweep, every interval, with no self-correction.
        A non-dict parse reads as empty instead.
        """
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except Exception:
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return raw if isinstance(raw, dict) else {}

    @staticmethod
    def _hash_file(path: Path) -> str:
        if is_sensitive_path(str(path)):
            raise PermissionError(f"Refusing to hash sensitive path: {path}")
        h = hashlib.sha256()
        with open_shared(path) as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()
