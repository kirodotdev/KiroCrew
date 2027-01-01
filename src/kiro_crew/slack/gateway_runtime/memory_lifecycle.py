"""Memory preparation, repair, embeddings and migration around boot.

The one gateway-lifetime preparation worker behind ``MemoryStartup`` and its fence,
the paced member-store repair loop, in-process embeddings with the model download,
and the one-shot legacy markdown-to-vector migration with its re-embed sweep.

The service construction itself (``_init_services``) lives in ``service_boot.py``,
where the memory-store seam and hot-reload audits read it.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import time

    from kiro_crew.slack.gateway import (
        BACKLOG_LOAD_COOLDOWN_SECS,
        Any,
        GatewayOrchestrator,
        asyncio,
        embedding_model_is_custom,
        get_shared_embedder,
        logger,
        maintenance_executor,
        make_sync_embed_fn,
        model_file_present,
        peek_ready_shared_embedder,
        reconcile_store_embedding_space,
        reembed_progress,
        shutdown_event,
        start_background_model_download,
        store_embedding_space_is_stale,
    )


def _initialize_memory_worker(self: GatewayOrchestrator, dashboard_state: Any = None) -> bool:
    """Restore and open the already-wired memory objects after readiness.

    *dashboard_state* is the dashboard the worker was scheduled for. The
    dashboard starts this worker before it returns its state to the gateway, so
    ``self.dashboard_state`` can still be unset when the prefetch reads it.
    """
    from kiro_crew.boot_timing import timed_step
    from kiro_crew.config.loader import data_home
    from kiro_crew.context import reset_memory_caches
    from kiro_crew.cron_service.identity import (
        migrate_legacy_member_schedules,
        migrate_member_named_template_schedules,
    )
    from kiro_crew.cron_service.owner_grant import migrate_owner_grants
    from kiro_crew.memory_backup import apply_pending_member_restores
    from kiro_crew.memory_stores import repair_legacy_member_stores

    startup = self._memory_startup
    if startup is None:
        return False
    try:
        with startup.worker(), timed_step("total"):
            # The first recall after readiness embeds its query, and an embed
            # off the loop waits for a cold model load rather than answering
            # keyword-only, so that recall would pay the whole load. Boot never loads the model on its own (see
            # _wait_then_backfill), so start the load now, beside preparation;
            # it never blocks, and a gateway that never recalls unloads the
            # model on the usual idle clock. Only when vector memory has a
            # model to use (no model file: keyword-only recall).
            if getattr(self.vector_memory, "embed_fn", None) is not None:
                try:
                    with timed_step("embedder_prefetch"):
                        get_shared_embedder().prefetch()
                except Exception:  # noqa: BLE001 -- a hint; recall makes the same attempt
                    logger.debug("Embedding model prefetch skipped", exc_info=True)
            try:
                assert self.ctx_builder is not None
                memory = self.ctx_builder.memory
                with timed_step("reset_memory_caches"):
                    reset_memory_caches(memory)
                # The gateway's one run of the pre-identity member store
                # upgrade. The CLI prologue skips `gateway` because the boot
                # path admits no new work before the dashboard socket accepts
                # requests; this worker runs after readiness, before pending
                # restores and before any consumer resolves a member. A no-op
                # when nothing needs repair; never raises.
                with timed_step("repair_legacy_member_stores"):
                    upgraded = repair_legacy_member_stores()
                if upgraded:
                    logger.info("Upgraded member memory stores: %s", ", ".join(upgraded))
                # Then the schedules those stores' members own, once, before
                # the scheduler arms (it waits on this barrier). Same store
                # directory the gateway's CronService uses; never raises.
                with timed_step("migrate_legacy_member_schedules"):
                    captured = migrate_legacy_member_schedules(data_home())
                if captured:
                    logger.info(
                        "Captured the member execution of %d pre-identity schedule(s)",
                        len(captured),
                    )
                # Then an owner's schedule whose capture runs a crew member's name
                # as a bare template, onto that member, under the same barrier.
                # Never raises.
                with timed_step("migrate_member_named_template_schedules"):
                    moved = migrate_member_named_template_schedules(data_home())
                if moved:
                    logger.info(
                        "Moved %d schedule(s) naming a crew member onto that member",
                        len(moved),
                    )
                # Then, once ever, the Bot grant of each job a Bot made before
                # cron_add stored one (cron_service.owner_grant). Never raises.
                with timed_step("migrate_owner_grants"):
                    stamped = migrate_owner_grants(data_home())
                if stamped:
                    logger.info("Gave %d Bot job(s) their Bot's approval mode", len(stamped))
                if startup.stopped:
                    return False
                with timed_step("apply_pending_member_restores"):
                    restored = apply_pending_member_restores(
                        should_stop=lambda: startup.stopped, on_error=startup.fail_store
                    )
                if startup.stopped:
                    return False
                # Preparation walks every memory row through SQLite's B-tree, one
                # page at a time out of file order; on a cold page cache that is
                # a random read per page. Read the files front to back first, and
                # then the knowledge library, whose first search reads every
                # item's vector the same way (14.2 s on a 435 MB library, against
                # 1.3 s in order). Started after readiness, so the read never
                # competes with the boot path, and after the pending restores,
                # which rename these files: on Windows an open read handle would
                # make that rename fail.
                try:
                    from kiro_crew.page_cache import prefetch as _prefetch_pages

                    _state = (
                        dashboard_state if dashboard_state is not None else self.dashboard_state
                    )
                    _knowledge = getattr(_state, "_knowledge_store", None)
                    with timed_step("page_prefetch_start"):
                        _prefetch_pages(
                            (
                                getattr(self.vector_memory, "_db_path", None),
                                getattr(memory, "_index_db", None),
                                getattr(_knowledge, "_db_path", None),
                            ),
                            name="kc-memory-prefetch",
                        )
                except Exception:  # noqa: BLE001 -- a hint only
                    logger.debug("Memory page prefetch skipped", exc_info=True)
                if "default" not in startup.store_errors:
                    opening_vectors = False
                    try:
                        with timed_step("memory_init"):
                            memory.init()
                        opening_vectors = True
                        with timed_step("vector_init"):
                            self.vector_memory.init()
                        opening_vectors = False
                        with timed_step("rebuild_index"):
                            indexed = memory.rebuild_index()
                        logger.info("Global memory ready: FTS indexed %d files", indexed)
                    except Exception as exc:
                        from kiro_crew.memory_startup import (
                            damaged_database_remedy,
                            global_memory_remedy,
                        )

                        # Name what the failing step opened, so only the vector open
                        # names memory.db. The restore pass already ran, so no
                        # pending restore is the cause here.
                        db_path = getattr(self.vector_memory, "_db_path", None)
                        if opening_vectors:
                            remedy = damaged_database_remedy(db_path, exc) or global_memory_remedy(
                                db_path
                            )
                        else:
                            remedy = global_memory_remedy(getattr(memory, "_memory_dir", None))
                        startup.fail_store("default", exc, remedy=remedy)
                        self.vector_memory.close()
                if restored:
                    logger.info("Activated memory restores for %s", ", ".join(restored))
                if startup.store_errors:
                    logger.error(
                        "Memory preparation completed with unavailable stores: %s",
                        ", ".join(startup.store_errors),
                    )
                return startup.complete()
            finally:
                if startup.stopped:
                    # Stop cannot cancel a worker thread. Close its late
                    # handle before worker() releases the startup barrier.
                    self.vector_memory.close()
    except Exception as exc:
        startup.fail(exc)
        logger.error("Memory startup failed; memory operations remain unavailable", exc_info=True)
        return False


def _stop_memory_startup(self: GatewayOrchestrator) -> None:
    """Called off-loop; an in-flight initializer owns its own final close."""
    self._memory_repair_stop.set()
    # End the memory graph's build children now and remove their files. Only for
    # promptness: a child this misses exits when its stdin pipe closes, on Windows
    # when this gateway's pid is gone.
    try:
        from kiro_crew.memory_graph_service import stop_builds

        stop_builds()
    except Exception:  # noqa: BLE001 -- the stop goes on
        logger.warning("Memory graph builds not ended at stop", exc_info=True)
    startup = self._memory_startup
    if startup is not None and startup.stop():
        vector = getattr(self, "vector_memory", None)
        if vector is not None:
            vector.close()
        startup.release()


def _start_memory_after_ready(self: GatewayOrchestrator) -> None:
    """Start migrations and repair only after preparation and readiness."""
    startup = self._memory_startup
    if startup is None or startup.stopped or not startup.ready:
        return
    if "default" not in startup.store_errors and self._auto_migrate_task is None:
        self._auto_migrate_task = asyncio.create_task(self._auto_migrate_memory())
        self._background_tasks.add(self._auto_migrate_task)
        self._auto_migrate_task.add_done_callback(self._background_tasks.discard)
    if self._memory_repair_task is None:
        self._memory_repair_task = asyncio.create_task(self._repair_member_memory())
        self._background_tasks.add(self._memory_repair_task)
        self._memory_repair_task.add_done_callback(self._background_tasks.discard)


def _schedule_memory_preparation(
    self: GatewayOrchestrator, dashboard_state: Any = None
) -> "asyncio.Task[None] | None":
    """Publish the one restore/open task without yielding to its worker.

    The dashboard passes its own *dashboard_state*: it schedules this before it
    returns that state to the gateway, so ``self.dashboard_state`` is unset then.
    """
    if dashboard_state is None:
        dashboard_state = self.dashboard_state
    if self._memory_startup is None:
        return None
    if self._memory_startup_task is None:

        async def initialize() -> None:
            import contextvars

            from kiro_crew.executors import memory_preparation_executor

            # Its own thread, not asyncio.to_thread: the loop's default executor
            # is shared by every boot task, and admission stays closed while
            # this job waits for a free slot there. The context copy keeps
            # to_thread's contextvars behaviour.
            pool = memory_preparation_executor()
            run = contextvars.copy_context().run
            try:
                await asyncio.get_running_loop().run_in_executor(
                    pool, run, self._initialize_memory_worker, dashboard_state
                )
            except asyncio.CancelledError:
                await asyncio.to_thread(self._stop_memory_startup)
                raise
            finally:
                # A worker still running after cancellation keeps its thread
                # until it returns; stop() above already told it to close.
                pool.shutdown(wait=False)

        task = asyncio.create_task(initialize())
        self._memory_startup_task = task
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
    if dashboard_state is not None:
        dashboard_state.memory_startup_task = self._memory_startup_task
    return self._memory_startup_task


async def _wait_for_memory_preparation(self: GatewayOrchestrator) -> bool:
    """Keep consumers dormant during recovery while observing owner shutdown."""
    from kiro_crew.memory_startup import (
        MEMORY_PREPARATION_DEADLINE_SECONDS,
        MemoryStartupUnavailable,
        memory_startup_preparing,
        require_memory_prepared,
    )

    task = self._schedule_memory_preparation()
    if task is None:
        return True
    startup = self._memory_startup
    if startup is None:
        raise MemoryStartupUnavailable(
            "Memory preparation has no lifecycle owner. Restart the gateway."
        )
    stopping = asyncio.create_task(shutdown_event.wait())
    try:
        done, _ = await asyncio.wait(
            {task, stopping},
            timeout=MEMORY_PREPARATION_DEADLINE_SECONDS,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if stopping in done or shutdown_event.is_set():
            startup.stop()
            return False
        if task not in done:
            # The preparation pass crossed its last-resort backstop with no
            # result. The ceiling sits well above the realistic worst case (see
            # MEMORY_PREPARATION_DEADLINE_SECONDS), so crossing it means a
            # wedged file lock or a stuck store open that will not return on its
            # own, not merely a slow pass. The worker thread cannot be
            # cancelled, so flip the fence to a terminal failure instead of
            # leaving it preparing forever — turns then get an actionable error
            # naming a restart rather than endlessly answering that recovery is
            # "still running". Keep the owner recovery shell reachable until the
            # owner requests shutdown.
            if memory_startup_preparing():
                startup.fail(
                    MemoryStartupUnavailable(
                        "Memory preparation did not finish within "
                        f"{int(MEMORY_PREPARATION_DEADLINE_SECONDS)}s and appears stuck "
                        "(a restore or store open is not returning)."
                    )
                )
                logger.error(
                    "Memory preparation exceeded its %ss deadline; marking it failed so "
                    "agent turns stop blocking. Dashboard recovery remains available.",
                    int(MEMORY_PREPARATION_DEADLINE_SECONDS),
                )
                await stopping
                startup.stop()
                return False
        await task
        if startup.stopped:
            return False
        try:
            require_memory_prepared()
        except MemoryStartupUnavailable:
            # A failed pass has no consumers to start. Keep its owner
            # recovery shell reachable until the owner requests shutdown.
            logger.error("Memory preparation failed; dashboard recovery remains available")
            await stopping
            startup.stop()
            return False
    except asyncio.CancelledError:
        startup.stop()
        task.cancel()
        raise
    finally:
        stopping.cancel()
        await asyncio.gather(stopping, return_exceptions=True)
    # Cancelling the event waiter yielded once more. Observe a stop that
    # arrived during its cleanup before run() starts any consumers.
    if shutdown_event.is_set():
        startup.stop()
        return False
    return not startup.stopped


def _repair_member_memory_once(self: GatewayOrchestrator) -> None:
    """Visit one already-open memory store using the ready shared model."""
    from kiro_crew.context import cached_vector_store_entries
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    if self._memory_repair_stop.is_set() or reembed_progress().is_active():
        return
    entries_by_name = dict(cached_vector_store_entries())
    global_store = getattr(self, "vector_memory", None)
    if global_store is not None:
        # Global is wired directly onto the gateway rather than into the
        # named-store cache. Prefer that active handle if a malformed cache
        # ever repeats the reserved identity; repair never opens a store it does not hold.
        entries_by_name[DEFAULT_MEMORY_STORE] = global_store
    from kiro_crew.vector_memory_runtime.embedding_repair import (
        drop_fresh_vectors,
        has_fresh_vectors,
    )

    entries = sorted(entries_by_name.items())
    if not entries:
        return
    # Every open store, every visit: one whose -wal was deleted loses its commits on close.
    migration = self._auto_migrate_task
    for name, store in entries:
        if name == DEFAULT_MEMORY_STORE and migration is not None and not migration.done():
            continue  # the boot migration owns Global until it finishes
        try:
            store.reopen_if_wal_unlinked()
        except Exception:  # one store's failure must not stop every store's repair
            logger.warning("Memory store %s: write-ahead log check failed", name, exc_info=True)
    # Rows just written without a vector (a V2 consolidation, a private lesson)
    # get every other visit. That visit serves every store holding such rows, one
    # bounded batch each, so new rows wait about two visits however many stores
    # have them, and the old-row rotation keeps the other half of the visits. The
    # embedder serves a waiting interactive search before each bulk row.
    fresh_cursor = getattr(self, "_memory_repair_fresh_cursor", "")
    fresh = [entry for entry in entries if has_fresh_vectors(entry[1])]
    if fresh and getattr(self, "_memory_repair_fresh_turn", True):
        self._memory_repair_fresh_turn = False
        # Start after the store served last, so a turn cut by a stop resumes there.
        later = [entry for entry in fresh if entry[0] > fresh_cursor]
        for index, (name, store) in enumerate(later + fresh[: len(fresh) - len(later)]):
            # A model rebuild started mid-turn counts each store's rows when it
            # reaches it; filling one first would leave its total short.
            if self._memory_repair_stop.is_set() or reembed_progress().is_active():
                return
            if index:
                from kiro_crew import resource_status

                # The pressure that stops the backlog sweep between rows: one
                # store a turn then, as before, and the rest stay queued.
                status = resource_status.probe()
                if status.under_pressure or status.memory_pressure_held or status.gateway_cap_low:
                    return
            self._memory_repair_fresh_cursor = name
            swept = False
            try:
                swept = self._repair_store_once(name, store, fresh=True)
            except Exception:  # one store's failure must not stop the others
                logger.warning("Memory store %s: new-row embedding deferred", name, exc_info=True)
            finally:
                if not swept:
                    # Turned away (unavailable, provider-owned, no model, failed):
                    # its rows keep NULL for the paged sweep and stop jumping the rotation.
                    drop_fresh_vectors(store)
            if not swept and peek_ready_shared_embedder() is None:
                # No model after a turn-away: end the turn rather than wait out a
                # cold load for every store; the rest keep their rows queued.
                # shortcut: a provider-owned store with the model unloaded also
                # ends it; the rest then wait one more turn.
                return
        return
    name, store = next(
        (entry for entry in entries if entry[0] > self._memory_repair_cursor), entries[0]
    )
    # Advance before validation/inference so a broken member cannot starve
    # healthy members. Cache access never creates or opens another store.
    self._memory_repair_cursor = name
    self._memory_repair_fresh_turn = True
    self._repair_store_once(name, store, fresh=False)


def _repair_store_once(self: GatewayOrchestrator, name: str, store: Any, *, fresh: bool) -> bool:
    """Repair one store's missing vectors. True once its bounded sweep ran."""
    from kiro_crew.boot_timing import timed_step
    from kiro_crew.embeddings import wait_for_cold_shared_embedder
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, require_memory_store
    from kiro_crew.vector_memory_runtime.embedding import _COLD_LOAD_RETRY_SECS

    require_memory_store(name)
    from kiro_crew.memory_provider.resolver import builtin_background_allowed

    if not builtin_background_allowed(name):
        return False
    if name == DEFAULT_MEMORY_STORE:
        migration = self._auto_migrate_task
        if migration is not None and not migration.done():
            # The boot migration owns Global until both its migration and
            # full repair phases finish. It runs on another executor, so a
            # standing repair here would otherwise mutate the same store.
            return False
    if self._memory_repair_stop.is_set():
        return False
    import os

    from kiro_crew import resource_status
    from kiro_crew.memory_dream import person_turn_running

    # Idle: no chat turn and under half a runnable task per core (no load
    # average, as on Windows, reads as busy).
    def host_idle() -> bool:
        load = resource_status._read_load_per_cpu(os.cpu_count() or 1)
        return load is not None and load < 0.5 and not person_turn_running(self)

    # The embedder loads in this process or a plain child of it, so a low cap
    # on the gateway's own cgroup holds the backlog as well as agent pressure.
    def memory_ample() -> bool:
        status = resource_status.probe()
        return status.decision_posture == resource_status.POSTURE_AMPLE and not (
            status.memory_pressure_held or status.gateway_cap_low
        )

    loaded_at = getattr(self, "_memory_backlog_loaded_at", None)
    if loaded_at is None:
        loaded_at = self._memory_backlog_loaded_at = {}

    def backlog_may_load() -> bool:
        # Bound cold loads even for rows that never embed, without requiring
        # progress from a visit that may stop as soon as the host turns busy.
        if not (host_idle() and memory_ample()):
            return False
        previous = loaded_at.get(name)
        if previous is not None and time.monotonic() - previous < BACKLOG_LOAD_COOLDOWN_SECS:
            return False
        return store.has_pending_embeddings()

    if host_idle() and memory_ample():
        from kiro_crew.memory_self_repair import repair_visit

        # Model-free row repairs, before any model decision: they need none.
        try:
            repair_visit(store, lambda: self._memory_repair_stop.is_set() or not host_idle())
        except Exception:  # noqa: BLE001 - left for a later visit; the embedding sweep still runs
            logger.debug("Memory self-repair deferred", exc_info=True)
    backend = peek_ready_shared_embedder()
    # The store whose backlog alone keeps the model resident, or "".
    owner = getattr(self, "_memory_backlog_model", "") if backend is not None else ""
    if backend is None:
        # Fresh rows load an idle-unloaded model. The backlog alone loads it only
        # while the host is idle and memory is ample.
        loaded = (fresh or backlog_may_load()) and wait_for_cold_shared_embedder(
            _COLD_LOAD_RETRY_SECS, self._memory_repair_stop.is_set
        )
        if loaded and not fresh:
            loaded_at[name] = time.monotonic()
        owner = name if loaded and not fresh else ""
        self._memory_backlog_model = owner
        if not loaded:
            # No model yet: only the model-free lesson-dedup rollback can run.
            from kiro_crew.memory_lesson_dedup import rollback_if_off

            rollback_if_off(store)
            return False
    elif fresh:
        self._memory_backlog_model = owner = ""
    owned = bool(owner)

    def release_backlog_model() -> None:
        # Unloads only a model nothing else used for a minute or has queued.
        evict = getattr(peek_ready_shared_embedder(), "evict_if_idle", None)
        if owned and callable(evict) and evict(60.0):
            self._memory_backlog_model = ""

    if owned and not (host_idle() and memory_ample()):
        release_backlog_model()
        return False
    import logging

    # A store's first reconcile in this process keeps its INFO line, the startup
    # measurement; the standing loop's later visits, every 30 s or so, log at DEBUG.
    timed = getattr(self, "_memory_repair_timed", None)
    if timed is None:
        timed = self._memory_repair_timed = set()
    level = logging.DEBUG if name in timed else logging.INFO
    timed.add(name)
    with timed_step("reconcile_store_repair", level=level):
        reconcile_store_embedding_space(store)
    if not store.has_pending_embeddings() and not store_embedding_space_is_stale(store):
        # Only the store whose backlog loaded the model hands it back here:
        # another store's empty visit must not evict a drain still running.
        if owner == name:
            release_backlog_model()
        return False
    if store.embed_fn is None:
        store.embed_fn = make_sync_embed_fn()
    import contextlib

    from kiro_crew.embeddings import bulk_backlog_boost
    from kiro_crew.vector_memory_runtime.embedding_repair import pending_rows_at_least

    # The backlog stops between rows under memory pressure, and on a model it
    # loaded itself also for a turn or a busy host; queued fresh rows do not.
    def should_stop() -> bool:
        if self._memory_repair_stop.is_set():
            return True
        if fresh:
            return False
        status = resource_status.probe()
        if status.under_pressure or status.memory_pressure_held or status.gateway_cap_low:
            return True
        return owned and not host_idle()

    # A store with 500+ rows waiting drains at the backlog duty while the host
    # is idle, asked again before every paced row.
    try:
        backlog = pending_rows_at_least(store, 500)
    except Exception:  # noqa: BLE001 - the boost is optional; the sweep still runs
        logger.debug("Backlog count failed; sweeping at the default duty", exc_info=True)
        backlog = False
    boost = bulk_backlog_boost(host_idle) if backlog else contextlib.nullcontext()
    with boost:
        # A visit for new rows takes up to 128 a kind, unpaced and on the normal
        # class, so 100 lessons saved at once get their vectors in one visit; a
        # waiting interactive search still goes before each row. The old-row
        # backlog stays paced, 16 a kind.
        store.backfill_missing_embeddings(
            pace=not fresh, max_rows_per_kind=128 if fresh else 16, should_stop=should_stop
        )
    return True


async def _repair_member_memory(self: GatewayOrchestrator) -> None:
    """Run one paced repair loop across already-open V1 and V2 stores.

    Each visit also gives Dreaming (``memory.dream``) its turn; with the flag off
    that reads the flag and nothing else.
    """
    from kiro_crew import memory_dream
    from kiro_crew.executors import memory_background_executor

    def start_graph_build() -> None:
        # The memory graph's layout of each store with memories, open in this
        # gateway or not, built once before its Graph tab is first opened and
        # adopted once it exits, the store written last first and a capped number
        # per start (memory_graph_service.start_due_build). The service admits no child after
        # the stop signal; this keeps a pass queued before the stop
        # from opening store files while the stop closes them.
        if self._memory_repair_stop.is_set():
            return
        from kiro_crew.context import cached_vector_store_entries
        from kiro_crew.memory_graph_service import start_due_build
        from kiro_crew.memory_provider.resolver import builtin_background_allowed
        from kiro_crew.memory_startup import require_memory_ready
        from kiro_crew.memory_stores import (
            DEFAULT_MEMORY_STORE,
            active_store_names,
            require_memory_store,
            resolve_store_path,
        )

        def admitted(name: str) -> bool:
            # The store resolver's check that the repair pass makes of a store,
            # and the startup gate a cached handle passes before it is opened
            # (a store whose recovery failed is refused, as a graph read is).
            try:
                require_memory_ready(name)
                require_memory_store(name)
            except Exception:  # noqa: BLE001 -- skipped this pass, as repair skips it
                logger.debug("Memory graph build skips store %s", name, exc_info=True)
                return False
            return True

        named = dict(cached_vector_store_entries())
        named.pop(DEFAULT_MEMORY_STORE, None)
        default = getattr(self, "vector_memory", None)
        stores: list[tuple[str, Any]] = [
            (name, store)
            for name, store in [(DEFAULT_MEMORY_STORE, default), *sorted(named.items())]
            if getattr(store, "_db_path", None) is not None
        ]
        # Every other store too, by its database path: the pass builds it without
        # opening it, and its first graph read reconciles it (start_due_build).
        # No stat here: the pass stats only a store it has still to ask, and a
        # missing database is never built.
        for name in active_store_names():
            if name == DEFAULT_MEMORY_STORE or name in named:
                continue
            try:
                db_path = resolve_store_path(name)
            except Exception:  # noqa: BLE001 -- skipped this pass, as an unusable store
                logger.debug("Memory graph build skips store %s", name, exc_info=True)
                continue
            stores.append((name, db_path))
        start_due_build(
            stores,
            lambda name: builtin_background_allowed(None if name == DEFAULT_MEMORY_STORE else name),
            admitted,
        )

    loop = asyncio.get_running_loop()
    while not self._memory_repair_stop.is_set():
        # Each visit asks per store: a store a provider replaces is left exactly as
        # it is, and one pinned to Crew's own memory keeps its repair and Dreaming.
        try:
            await loop.run_in_executor(
                memory_background_executor(), self._repair_member_memory_once
            )
        except asyncio.CancelledError:
            self._memory_repair_stop.set()
            raise
        except Exception:
            if not self._memory_repair_stop.is_set():
                logger.warning("Memory embedding repair deferred", exc_info=True)
        # Once the boot's migration and re-embedding are over, so a layout is not
        # built from vectors about to change.
        migrating = self._auto_migrate_task is not None and not self._auto_migrate_task.done()
        if not migrating and not reembed_progress().is_active():
            try:
                await loop.run_in_executor(memory_background_executor(), start_graph_build)
            except asyncio.CancelledError:
                self._memory_repair_stop.set()
                raise
            except Exception:
                logger.warning("Memory graph build start deferred", exc_info=True)
        try:
            await memory_dream.gateway_visit(self)
        except asyncio.CancelledError:
            self._memory_repair_stop.set()
            raise
        except Exception:
            logger.warning("Dreaming visit deferred", exc_info=True)
        await asyncio.sleep(30)


async def _start_embeddings(self: GatewayOrchestrator) -> None:
    """Wire in-process embeddings and kick background model download.

    The embed_fn_factory is wired unconditionally so that _try_embed()
    lazily rebinds embed_fn once the model file lands — no gateway
    restart required. If the model is already present (common case after
    first boot), embed_fn is bound immediately. Otherwise it is bound when the
    background download lands, because nothing else is sure to: session-start
    recall embeds only through a bound embed_fn and never reaches that lazy
    rebind, and the repair loop binds a store only when it has a row with no
    vector, so a fresh install would rank session-start memory by keyword.
    Without the file, an Ollama server backend is bound at once too: it uses no
    model file.
    """
    from kiro_crew.embeddings import ollama_backend_selected

    self.vector_memory.embed_fn_factory = make_sync_embed_fn
    if model_file_present():
        self.vector_memory.embed_fn = make_sync_embed_fn()
        logger.info("In-process embeddings ready (model already present)")
    elif ollama_backend_selected():
        # The download below declines this provider and logs that it does.
        self.vector_memory.embed_fn = make_sync_embed_fn()
    elif embedding_model_is_custom():
        # No download will fix this — the operator has to correct the path.
        # resolve_custom_model() already logged the specific reason.
        logger.warning(
            "Custom embedding model is not usable — memory falls back to keyword "
            "search. Run 'kirocrew doctor' for the reason."
        )
    else:
        logger.info(
            "Embedding model not yet present — downloading in background; "
            "memory falls back to keyword search until ready"
        )
    self._model_download_task = start_background_model_download()
    if self._model_download_task is None:
        return

    def _bind_when_downloaded(task: "asyncio.Task[bool]") -> None:
        """Bind embed_fn on every open store once the model file is in place.

        Binding loads nothing: the first embed, or the early load at admission,
        loads the model. A store that opens after the download binds itself.
        """
        if task.cancelled():
            return
        failure = task.exception()
        if failure is not None:
            # Reading the exception marks it retrieved, so asyncio will not report
            # it when the task is collected: leave the trace here.
            logger.debug("Embedding model download raised", exc_info=failure)
            return
        if not task.result():
            return
        from kiro_crew.context import cached_vector_store_entries
        from kiro_crew.vector_memory_runtime.embedding import bind_embed_fn_where_unset

        stores = [self.vector_memory, *(store for _name, store in cached_vector_store_entries())]
        if bind_embed_fn_where_unset(stores, make_sync_embed_fn()):
            logger.info("In-process embeddings ready (model downloaded)")

    self._model_download_task.add_done_callback(_bind_when_downloaded)


async def _auto_migrate_memory(self: GatewayOrchestrator) -> None:
    """Migrate legacy markdown memory into the vector store, then backfill.

    Runs once at boot as a fire-and-forget background task. Two idempotent
    phases, all blocking work offloaded to the maintenance executor so the
    event loop is never stalled:

      1. Migrate (gated on ``memory.migrated`` being False): parse legacy
         markdown/lessons via ``migrate_from_markdown``, flip
         ``memory.migrated`` to True (even for a fresh install with zero
         legacy entries, so everyone lands in vector-only mode), sync the
         live consolidator, and acknowledge via an audit event + log line.
      2. Re-embed sweep (independent of phase 1): embed any episodic rows
         written without a vector (migrated before the model landed) and
         rebuild the FAISS index. Self-healing across boots. Gated on a cheap
         non-loading probe FIRST — nothing pending and a current vector space
         means the sweep returns without loading the embedding model at all,
         so a steady-state boot never pays its ~1GB RSS. Only once there is
         work does it wait on model readiness.

    Never raises: any failure is logged and leaves ``migrated`` unchanged so
    the next boot retries. Boot survives regardless.
    """
    from kiro_crew.memory import legacy_memory_present
    from kiro_crew.memory_startup import memory_store_startup_error

    if memory_store_startup_error():
        logger.warning("Global memory migration deferred until owner recovery and restart")
        return
    from kiro_crew.memory_provider.resolver import builtin_background_allowed

    if not await asyncio.to_thread(builtin_background_allowed):
        logger.info("Memory migration and re-embedding wait: a provider replaces Crew's memory")
        return

    # Every dereference lives inside the try so the "never raises" contract
    # above holds even on a boot where ``_init_services`` never ran (or was
    # stubbed): this is a fire-and-forget task, so an escaping exception is
    # only surfaced later as an unretrieved-task error, far from its cause.
    loop = asyncio.get_running_loop()
    try:
        # ``Any``: mypy checks the nested sweep below without this function's
        # ``is None`` narrowing.
        store: Any = getattr(self, "vector_memory", None)
        if store is None:
            logger.debug("auto-migrate skipped: vector memory not initialised")
            return
        # Reconcile BEFORE phase 1 when the backend is ALREADY usable. A ready
        # backend makes migration write real vectors, and write_episodic's
        # FAISS dedup search would then query an index built at the previous
        # model's dimensionality — faiss raises on the mismatch, which aborts
        # migration AND phase 2, so the store would never reconcile, on every
        # boot. No waiting here on purpose: when the backend is NOT ready,
        # migration writes NULL vectors and skips the FAISS search entirely,
        # so there is nothing to reconcile ahead of, and waiting would delay
        # first-boot migration behind the model download.
        if get_shared_embedder().is_ready():
            await loop.run_in_executor(
                maintenance_executor(), reconcile_store_embedding_space, store
            )
        # ── Phase 1: migrate ──
        if not self._cfg.memory.migrated:
            # Bind embed_fn so migration writes real vectors when the model
            # is already present; otherwise rows are written NULL and the
            # sweep below (or a later boot) backfills them.
            if store.embed_fn is None and model_file_present():
                store.embed_fn = make_sync_embed_fn()

            had_legacy = await loop.run_in_executor(maintenance_executor(), legacy_memory_present)
            counts = {"semantic": 0, "episodic": 0, "skipped": 0}
            if had_legacy:
                counts = await loop.run_in_executor(
                    maintenance_executor(), store.migrate_from_markdown
                )
            # Flip the flag for everyone (fresh installs included) so the
            # app enters vector-only mode and stops writing markdown.
            await self._set_memory_migrated(True)
            self._cfg.memory.migrated = True
            if self.consolidator is not None:
                self.consolidator._migrated = True
            summary = (
                f"semantic={counts['semantic']} episodic={counts['episodic']} "
                f"skipped={counts['skipped']}"
            )
            try:
                await loop.run_in_executor(
                    maintenance_executor(),
                    store._log_event,
                    "migration",
                    "system",
                    "auto_migrate",
                    None,
                    summary,
                    "auto",
                )
            except Exception:
                logger.debug("auto-migrate audit log failed", exc_info=True)
            logger.info("Auto-migrated legacy memory: %s", summary)

        # ── Phase 2: re-embed sweep ──
        # Wait (non-blocking to boot — we are our own task) for the model, so
        # rows written NULL during phase 1 get vectors.
        if not model_file_present() and self._model_download_task is not None:
            try:
                await self._model_download_task
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("model download task errored", exc_info=True)
        # Gate on EMBEDDER READINESS, not on the bundled GGUF being on disk.
        # model_file_present() is a proxy that only means anything for the
        # file-backed llama.cpp backend: a backend installed via
        # register_embedding_backend() (remote endpoint, ONNX, ...) can be
        # ready with no local file at all, and gating on the file would leave
        # it outside this block entirely — so its foreign vectors would never
        # be reconciled. Readiness is the property actually required here.

        def _wait_then_backfill() -> int:
            from kiro_crew.boot_timing import timed_step

            # Probe for work BEFORE touching the embedder. wait_ready() below
            # calls _kick_background_load(), which mmaps the ~700MB GGUF and
            # allocates its KV/compute buffers — the single largest chunk of
            # gateway RSS. A boot with nothing to embed would otherwise pay
            # all of it for a sweep that embeds zero rows. Both probes here are
            # non-loading: has_pending_embeddings() is three LIMIT-1 SELECTs,
            # and store_embedding_space_is_stale() compares signatures built
            # from model_id/dim, which are set when the backend is CONSTRUCTED.
            # Deliberately NOT reconcile_store_embedding_space(): that one is
            # destructive and refuses to clear against an unready backend, so
            # it is the wrong tool for a question asked before the load.
            has_pending = getattr(store, "has_pending_embeddings", None)
            # A store without the probe (a stub, a foreign implementation) is
            # treated as having work rather than silently losing its sweep.
            pending = has_pending() if callable(has_pending) else True
            if not pending and not store_embedding_space_is_stale(store):
                logger.debug(
                    "Re-embed sweep: no rows pending and the stored vector space "
                    "is current — leaving the embedding model unloaded"
                )
                return 0
            embedder = get_shared_embedder()
            # wait_ready() is on the llama.cpp backend but not the
            # EmbeddingBackend ABC (a swapped-in backend may not support
            # blocking-wait); fall back to is_ready() when absent.
            wait_ready = getattr(embedder, "wait_ready", None)
            ready = wait_ready(timeout=120) if callable(wait_ready) else embedder.is_ready()
            if not ready:
                logger.info(
                    "Embedding model not ready within timeout; deferring "
                    "re-embed sweep to a later boot"
                )
                return 0
            if store.embed_fn is None:
                store.embed_fn = make_sync_embed_fn()
            # Reconcile BEFORE the sweep: a model change clears stale vectors
            # to NULL and the same sweep re-embeds them in one pass. Routed
            # through the shared chokepoint so every process that opens a
            # store reconciles identically (see reconcile_store_embedding_space).
            with timed_step("reconcile_store_backfill"):
                reconcile_store_embedding_space(store)
            return store.backfill_missing_embeddings()

        # memory_background_executor(), NOT maintenance_executor(): pacing
        # turns this from a ~72-minute worst case into a multi-hour one, and
        # mc-maint is a 4-worker pool documented as "reserved for the FAST
        # periodic sweeps + overlay rewrites" — parking one of its four slots
        # (mostly asleep) for a working day contradicts that reservation. Nor
        # mc-embed: turn context assembly runs there, and a sweep that
        # holds one of its workers for hours is one fewer for every turn. The
        # small mc-membg pool is shared only with consolidation, and the same
        # atexit shutdown hook covers it.
        from kiro_crew.executors import memory_background_executor

        await loop.run_in_executor(memory_background_executor(), _wait_then_backfill)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Auto-migration failed; will retry next boot", exc_info=True)


async def _set_memory_migrated(self: GatewayOrchestrator, value: bool) -> None:
    """Persist ``memory.migrated`` to config.json (config-lock guarded)."""
    from kiro_crew.dashboard.handlers.memory import _set_migrated

    await _set_migrated(value)
