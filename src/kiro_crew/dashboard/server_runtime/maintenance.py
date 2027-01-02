"""The tracked background maintenance both entrypoints start once the listener serves.

The warm-mint scavenge and its cleanup, the local decision model, the session search
indexer with the Older Sessions listing index build it runs first, the knowledge
orphan reclaim, the data home's owner-only mode repair, the old desktop driver's file
removal, the pinned-session order load, the own-address read for the ssh self-target
floor, and the carry-over of an install that used Kiro CLI.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    import functools

    from kiro_crew.dashboard.server import (
        _OWN_HOST_WARM_TASKS,
        DashboardState,
        chat,
        data_home,
        logger,
        shutdown_event,
        subprocess_executor,
        tighten_data_home,
        warm_own_host_names,
    )


def _register_connections_warm_lifecycle(app: web.Application, state: DashboardState) -> None:
    """Retire warm generations on cleanup; startup scavenging is kicked post-bind.

    The import sits inside the hook deliberately, against ``top-level-imports``, because
    ``no-new-work-on-gateway-boot-path`` governs this file and wins: importing
    ``connections.warm`` at module scope would pull its whole dependency graph -- the mint
    table, the provider registry, tool aliases, MCP discovery -- onto the one ordered thread
    between process start and the socket accepting requests. Startup scavenging is NOT an
    ``on_startup`` hook for the same reason: aiohttp runs those inside ``runner.setup()``,
    BEFORE the listener binds, so even a hook that only created the scavenge task put the
    synchronous import in front of the bind. Both entrypoints instead call
    ``_kick_connections_warm_scavenge`` strictly after ``_start_site`` returns.

    The cleanup hook is registered here, before ``runner.setup()`` freezes aiohttp's signal
    lists; it resolves the import only when a gateway is already stopping.
    """

    async def _connections_warm_shutdown(_app: web.Application) -> None:
        try:
            from kiro_crew.connections.warm import shutdown_warm_mint

            await shutdown_warm_mint()
        except Exception:  # noqa: BLE001 — one cleanup hook must not suppress later hooks
            logger.warning("Connections warm shutdown failed", exc_info=True)

    app.on_cleanup.append(_connections_warm_shutdown)


def _kick_connections_warm_scavenge(state: DashboardState) -> None:
    """Start the retired-endpoint migration and the crash-residue scavenge, post-bind.

    Called by both gateway entrypoints only after ``_start_site`` has returned, so the
    listener is already accepting requests. The deferred ``connections.warm`` import
    happens INSIDE the worker thread: resolving that dependency graph on the event loop
    would stall in-flight requests just as it would have stalled the bind.
    """

    def _scavenge_in_thread() -> None:
        # First, move any card entry off an endpoint the registry retired, so the
        # warm pool and the card read the current URL. Its own failure is logged
        # inside and never skips the scavenge.
        from kiro_crew.connections.endpoint_migration import migrate_retired_endpoints
        from kiro_crew.connections.warm import scavenge_warm_mint_artifacts

        migrate_retired_endpoints()
        scavenge_warm_mint_artifacts()

    async def _connections_warm_scavenge() -> None:
        try:
            await asyncio.to_thread(_scavenge_in_thread)
        except Exception:  # noqa: BLE001 — fail closed by retaining unproved residue
            logger.warning("Connections warm artifact scavenging failed", exc_info=True)

    task = asyncio.create_task(_connections_warm_scavenge())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_tab_index_warm(state: DashboardState) -> None:
    """Build the transcript tab-id index once, post-bind, with the runtime fabric on
    (``dashboard.tab_index_warm_fabric.kick_tab_index_warm``); off nothing starts, as on main.
    Called by both gateway entrypoints after ``_start_site``."""
    from kiro_crew.edition_locks import runtime_fabric_on

    if not runtime_fabric_on():
        return
    from kiro_crew import runtime_death  # noqa: PLC0415 -- on only
    from kiro_crew.agent_sdk import cut_commands_fabric  # noqa: PLC0415 -- on only
    from kiro_crew.dashboard import (  # noqa: PLC0415 -- on only
        open_tabs_fabric,
        person_chats_fabric,
        start_waits_push_fabric,
        tab_index_warm_fabric,
    )

    runtime_death.subscribe(cut_commands_fabric.note_death)  # what an engine's death cuts
    person_chats_fabric.bind(state)  # the lease table asks these tabs whose chat it places
    start_waits_push_fabric.bind(state)  # a start's wait shows on its chat's row
    open_tabs_fabric.bind(state)  # a chat is on the list of open tabs once its turn starts
    tab_index_warm_fabric.kick_tab_index_warm(state)


def _kick_local_decision_model(state: DashboardState) -> None:
    """Start the local decision model the provider names, post-bind.

    Called by both gateway entrypoints only after ``_start_site`` has returned. The
    import and the config read happen off the event loop, under the provider-switch
    lock, so a gateway with no local model configured pays one thread hop after the
    listener is serving and a switch made meanwhile is never undone by a stale read.
    """

    loop = asyncio.get_running_loop()

    def _tell_dashboards() -> None:
        # Who gets a decision's text changes with it, so open cards read their answers again.
        with contextlib.suppress(RuntimeError):  # The loop closed: no dashboard is left.
            loop.call_soon_threadsafe(state.push_refresh, "decisions")

    async def _resume() -> None:
        try:
            from kiro_crew.dashboard.handlers.decisions import resume_local_decision_model

            preset = await resume_local_decision_model(_tell_dashboards)
        except Exception:  # noqa: BLE001 - an optional subsystem never fails the gateway
            logger.warning("local decision model: resume at startup failed", exc_info=True)
            return
        if preset:
            logger.info("local decision model: starting %s", preset)

    task = asyncio.create_task(_resume())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_display_verdicts(state: DashboardState) -> None:
    """Turn on the stored display-redaction verdicts, post-bind, off the loop.

    ``display_verdicts.enable`` loads the token-signing subkey, computes the
    rules version (hashing the rule source files) and sweeps orphaned
    sidecars, so it runs on a worker thread after the listener is serving.
    Until it returns, renders use the per-process cache exactly as before.
    """

    def _enable_in_thread() -> None:
        from kiro_crew.dashboard import display_verdicts

        display_verdicts.enable(data_home())

    async def _display_verdicts_enable() -> None:
        try:
            await asyncio.to_thread(_enable_in_thread)
        except Exception:  # noqa: BLE001 -- verdicts are an optimisation only
            logger.warning("display verdicts could not be enabled", exc_info=True)

    task = asyncio.create_task(_display_verdicts_enable())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_driver_removal(state: DashboardState) -> None:
    """Remove the old downloaded desktop driver's files, post-bind, off the loop.

    ``computer_use.driver_removal_migration`` lstats a closed list under
    ``<data-home>/computer-use/`` and removes what an older release installed there. It
    runs on a worker thread after the listener is serving, every start: an entry it
    could not remove (a file held open on Windows) is tried again at the next one.
    """

    def _remove_in_thread() -> None:
        from kiro_crew.computer_use import driver_removal_migration

        driver_removal_migration.run(data_home())

    async def _driver_removal() -> None:
        try:
            await asyncio.to_thread(_remove_in_thread)
        except Exception:  # noqa: BLE001 -- a leftover file never fails the gateway
            logger.warning("computer use: removing the old driver's files failed", exc_info=True)

    task = asyncio.create_task(_driver_removal())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_kiro_cli_carry_over(state: DashboardState) -> None:
    """Carry an install that used Kiro CLI over to Kiro Crew's engine, post-bind, off the loop.

    Remembers that the install used Kiro CLI (``kiro_cli_install.remember``), then
    copies the MCP sign-ins the Kiro CLI harness kept into the grant vault
    (``mcp_grant_import``), once per data home. Both read the config and
    the file system, so they run on a worker thread once the listener is serving.
    """

    def _carry_over_in_thread() -> None:
        from kiro_crew.kiro_cli_install import remember
        from kiro_crew.mcp_grant_import import copy_kiro_cli_sign_ins

        remember()
        copy_kiro_cli_sign_ins()

    async def _kiro_cli_carry_over() -> None:
        try:
            await asyncio.to_thread(_carry_over_in_thread)
        except Exception:  # noqa: BLE001 -- carrying old settings over never fails the gateway
            logger.warning("could not carry the Kiro CLI install over", exc_info=True)

    task = asyncio.create_task(_kiro_cli_carry_over())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _kick_owner_only_sweep(state: DashboardState) -> None:
    """Repair the data home's file modes as a tracked background task, post-bind.

    ``tighten_data_home`` walks the data home's session, log and memory stores, so
    its cost grows with the user's history, and on a healthy install it finds
    nothing to change: it must not sit between process start and the socket
    accepting requests (``no-new-work-on-gateway-boot-path``, items 3 and 4). Both
    gateway entrypoints call this only after ``_start_site`` has returned, and the
    walk runs on a worker thread. Nothing waits for it: what the services create is
    owner-only from creation, and the sweep changes modes without opening a file,
    so it releases no lock a store's connection holds. ``shutdown_event`` ends the
    walk at its next entry, so a stopping gateway does not wait out the sweep's
    budget in the executor. It takes its turn in the quiet queue, which starts it at
    most a minute after the last saved chat is back, headless included, and after ready in
    the API-only server, which brings none back.
    """
    from kiro_crew.dashboard import quiet_queue

    def _sweep_in_thread() -> None:
        tighten_data_home(data_home(), should_stop=shutdown_event.is_set)

    async def _owner_only_sweep() -> None:
        try:
            await asyncio.to_thread(_sweep_in_thread)
        except Exception:  # noqa: BLE001 -- a permission repair never fails the gateway
            logger.warning("owner-only sweep of the data home failed", exc_info=True)

    quiet_queue.run_when_quiet(state, quiet_queue.OWNER_ONLY_SWEEP, _owner_only_sweep)


def _kick_session_search_index(state: DashboardState) -> None:
    """Keep the session search candidate index caught up, in its OWN process.

    Without an indexer the index never gets built and search silently stays on
    the scan path — correct, and as slow as it was (measured 6.7 s per keystroke
    on a 2.96 GB corpus, against ~0.3 s indexed).

    The indexing itself runs in a spawned child process, not here. It is
    pure-Python CPU (read, ``casefold``, project, insert), so as an
    ``asyncio.to_thread`` call it held the GIL that this gateway's event loop
    needs: ``py-spy top --gil`` attributed 28% of all GIL-holding samples to it,
    and the loop showed ``event-loop heartbeat: lag 1.0-6.6s`` on an 84%-idle
    machine. See ``kiro_crew.history_index_worker`` for why a process rather than
    a thread, why spawn rather than fork, and why deletion stays here.

    This gateway keeps only the read-only query path, plus the one index write
    that belongs to deletion (``delete_session`` removes a session's indexed text
    before unlinking the transcript and aborts if it cannot).

    What is left here is supervision: start the child, restart it if it dies,
    stop it when this gateway stops. This task's ``finally`` does that when the task is
    cancelled. The exit and the in-place restart end this process with the task still
    running, so the same stop is registered with ``pre_exec_stops``, which both run: a
    child that outlived this process would go on writing the index under a copy of the
    data home made after the stop. A gateway that dies runs neither, and the child
    retires ITSELF once it sees this process is gone, which it re-checks on a short slice
    rather than once per pass.

    A failure to keep a child running is logged once and then left alone: a
    missing row costs one scanned file, so the honest response to an indexer that
    will not stay up is to keep serving searches from the transcripts.

    First in the quiet queue: its turn lasts until the search warm-up is done, and the
    supervision goes on after it.
    """
    from kiro_crew.dashboard import quiet_queue

    # The child's own pass cadence lives with the loop that honours it, in
    # ``history_index_worker``. Blocking calls (``Process.start`` costs a fresh
    # interpreter, ``stop`` waits on a signal) go through ``to_thread`` so the
    # event loop is never the thing that waits.
    def _migrate_index_schema() -> None:
        """Bring the index schema to the current version from ONE process.

        ``SessionSearchIndex._init_schema`` DROPs the tables when the stored
        ``user_version`` is stale, and the only thing guarding that is a
        per-PROCESS lock. This change introduces a second opener, so after a
        version bump the gateway and the child can both read the stale version
        and both run the DROP — the later one discarding the tables the earlier
        one just built, along with anything indexed in between. Nothing
        authoritative is lost (the rows derive from transcripts) but search falls
        back to scanning until a later pass repopulates it.

        Opening it here, before the child is started, means the on-disk version is
        already current when the child first opens and the gate cannot fire in two
        processes at once. Blocking, so the caller hands it to a thread.
        """
        log = state.conversation_log
        if log is None:
            return
        try:
            index = log._catalog_projection.search_index
        except Exception:  # noqa: BLE001 — search must survive a bad index
            logger.warning("Session search index schema migration failed", exc_info=True)
            return
        if not index.available:
            logger.warning(
                "Session search index is unavailable; the indexer will run but "
                "search falls back to scanning the transcripts"
            )

    def _warm_search() -> None:
        """Build the listing index, then pay the first search's query-independent cost.

        The one pass over the transcript heads at boot: the Older Sessions listing
        index is built first, so the first ``GET /api/sessions`` finds it built, and
        the search warm-up takes its window from that index. Runs once the index
        schema is current, off the loop and after readiness. ``shutdown_event``
        stops the build at its next check and skips the warm-up. Best effort: a
        failed build leaves the index for the first listing to build, and a failed
        warm-up only means the first search pays that cost itself. Last, the index's
        rows are kept on disk for the next start.
        """
        log = state.conversation_log
        if log is None:
            return
        # Looked up rather than called, so a log with no listing index still boots.
        warm_listing = getattr(log, "warm_listing_index", None)
        if warm_listing is not None:
            try:
                warm_listing(shutdown_event.is_set)
            except Exception:  # noqa: BLE001 — the first listing builds it instead
                logger.warning("Session listing index warm build failed", exc_info=True)
        if shutdown_event.is_set():
            return
        try:
            log.warm_search()
        except Exception:  # noqa: BLE001 — a warm-up must never stop indexing
            logger.warning("Session search warm-up failed", exc_info=True)
        save_listing = getattr(log, "save_listing_index", None)
        if save_listing is not None and not shutdown_event.is_set():
            try:
                save_listing()
            except Exception:  # noqa: BLE001 -- the next start reads them
                logger.warning("Session listing index save failed", exc_info=True)

    async def _session_vector_fill() -> None:
        """Embed the chunk store's pending text while ``session.semantic_search`` is on.

        Here rather than in the index worker because the embedding model is this
        process's singleton. Each step blocks on an embed, so it runs on a thread
        and the loop only sleeps between steps. See ``history_vectors_fill``.
        """
        log = state.conversation_log
        if log is None:
            return
        from kiro_crew.history_vectors_fill import FILL_IDLE_PAUSE_SECS, VectorFill

        fill = VectorFill(log)
        try:
            while not shutdown_event.is_set():
                try:
                    pause = await asyncio.to_thread(fill.step)
                except Exception:  # noqa: BLE001 — search must survive a bad store
                    logger.warning("Session vector fill step failed", exc_info=True)
                    pause = FILL_IDLE_PAUSE_SECS
                await asyncio.sleep(pause)
        finally:
            fill.close()

    async def _session_index_supervisor(warmed: asyncio.Event) -> None:
        log = state.conversation_log
        if log is None:
            # No transcript store on this gateway: nothing to index, and the
            # search path it would serve does not exist either.
            return
        # Deferred import, per ``no-new-work-on-gateway-boot-path``: this module
        # is reached only once the listener is already serving.
        from kiro_crew.edition_locks import runtime_fabric_on
        from kiro_crew.history_index_worker import EXIT_GRACE_SECS, SessionIndexWorkerSupervisor
        from kiro_crew.pre_exec_stops import register_pre_exec_stop

        # The supervisor refuses a transcript directory that is not an existing
        # absolute path, because the child would otherwise resolve it against
        # its own working directory and create it there.
        supervisor = SessionIndexWorkerSupervisor(log._dir)

        async def _end_with_the_gateway() -> None:
            supervisor.request_stop()
            await asyncio.get_running_loop().run_in_executor(
                subprocess_executor(),
                functools.partial(supervisor.reap, grace_secs=EXIT_GRACE_SECS),
            )

        unregister = register_pre_exec_stop("Session search index writer", _end_with_the_gateway)
        fill_task: "asyncio.Task[None] | None" = None
        try:
            await asyncio.to_thread(_migrate_index_schema)
            # A failed FIRST spawn is not treated differently from a child that dies
            # later: both fall into the poll loop, which retries with backoff and
            # eventually gives up for good. Returning here instead would let a
            # transient failure at boot -- memory pressure or an fd limit -- leave
            # search scanning transcripts for the whole life of the gateway. A
            # refusal that cannot improve by retrying, such as a transcript
            # directory that is not there, sets ``gave_up`` inside ``start`` and so
            # exits immediately.
            await asyncio.to_thread(supervisor.start)
            await asyncio.to_thread(_warm_search)
            warmed.set()
            if not supervisor.gave_up:
                # The fill drains what the worker chunks, so it lives as long as
                # the worker's supervision does.
                fill_task = asyncio.create_task(_session_vector_fill())
            while not supervisor.gave_up:
                wait_secs = await asyncio.to_thread(supervisor.poll)
                if runtime_fabric_on():
                    from kiro_crew.poll_clock_fabric import next_look  # noqa: PLC0415 -- on only

                    wait_secs = next_look(wait_secs)
                await asyncio.sleep(wait_secs)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — search must survive a bad indexer
            logger.warning("Session search index supervisor failed", exc_info=True)
        finally:
            if fill_task is not None:
                fill_task.cancel()
            # The child is reaped OFF this loop. ``terminate`` and ``join``
            # block, and a shutdown must not freeze the loop for seconds
            # (no-blocking-call-on-event-loop).
            #
            # ``request_stop`` is the non-blocking half — one ``waitpid`` and one
            # SIGTERM — so the child is already on its way down before anything
            # is awaited. The waiting half goes to a thread, shielded so that
            # cancelling THIS task does not cancel the reap with it.
            supervisor.request_stop()
            try:
                await asyncio.shield(asyncio.to_thread(supervisor.reap))
                unregister()
            except asyncio.CancelledError:
                # Cancelled mid-reap. The signal is already delivered and the
                # child is daemonic, so ``multiprocessing`` reaps it at
                # interpreter exit regardless; blocking the loop to wait here
                # would trade a leak that cannot happen for a stall that can.
                raise
            except Exception:  # noqa: BLE001 — the loop may already be closing
                logger.warning("Session search index writer did not stop cleanly", exc_info=True)

    async def _start_and_warm() -> None:
        warmed = asyncio.Event()
        task = asyncio.create_task(_session_index_supervisor(warmed))
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
        # A supervisor that ends before its warm-up ends this turn too.
        task.add_done_callback(lambda _task: warmed.set())
        await warmed.wait()

    quiet_queue.run_when_quiet(state, quiet_queue.SEARCH_WARM_UP, _start_and_warm)


def _kick_knowledge_orphan_reclaim(state: DashboardState) -> None:
    """Run the knowledge store's orphan sweep as a tracked background task, post-bind.

    ``KnowledgeStore.reclaim_orphans`` is data-scaled and takes SQLite's writer
    lock; run inside the constructor, on the event loop, before the socket
    bound, a large store stalls boot long enough for the runtime's timeouts to
    kill the gateway. Called only after ``_start_site``
    has returned, and the sweep itself runs on a worker thread (the store's
    connection is thread-local, so the worker gets its own), never on the loop.

    Only a store that construction already built is swept: ``setup_knowledge_routes``
    reads the lazy ``knowledge_store`` property at route registration, so on the
    dashboard entrypoint one always exists. Building one here would be new work
    on the boot path for an entrypoint that never registered the routes.

    Requests are being served while the sweep waits for its worker, and an
    ingest in progress is committed in several steps (source row, job, items,
    mentions), each of which reads as an orphan to the sweep's predicates. The
    sweep therefore runs inside the store's ``maintenance_window``: it waits
    for in-flight ingestion to drain, holds new ingestion off while it runs,
    and is skipped (logged, never forced) if ingestion does not drain in time.
    It takes its turn in the quiet queue.
    """
    from kiro_crew.dashboard import quiet_queue

    def _reclaim_in_thread() -> None:
        store = state._knowledge_store
        if store is None:
            return
        # The one-time rebuilds below read the whole library through SQLite's
        # B-tree, a random read per page on a cold cache. When one is pending
        # (the first start after an upgrade), read the file in order first so
        # they and the first search run from memory. A no-op afterwards.
        try:
            if store.has_pending_one_time_work():
                from kiro_crew.page_cache import read_now

                read_now((getattr(store, "_db_path", None),))
        except Exception:  # noqa: BLE001 -- a hint only
            logger.debug("Knowledge page prefetch skipped", exc_info=True)
        with store.maintenance_window() as quiescent:
            # The one-time builds first. Both take SQLite's writer lock for an
            # O(data) pass (the mentions index alone measured 9.2 s on a cold
            # 308k-mention library), so they run with ingestion held off: an
            # ingest waits at the gate instead of hitting busy_timeout.
            if quiescent:
                _one_time_builds(store)
                store.reclaim_orphans()
                # Same drained window: an interrupted agent-document ingest can
                # leave committed items that no agent_item_state row names, and
                # nothing on that path reaps them (see
                # KnowledgeStore.reclaim_agent_source_residue). Running it here
                # means it only ever sees fully-settled ingests.
                store.reclaim_agent_source_residue()
                # Entity pairs a later ingest's alias now bridges, merged with
                # ingestion held off so no mention lands on the merged row.
                from kiro_crew.knowledge.entity_resolution import merge_split_entities

                merge_split_entities(store)
        if not quiescent:
            # The store never drained. A window that did not drain yields while
            # still holding the gate's condition lock, and ingestion releases
            # the gate on the event loop, so the builds run only after the
            # window has been left: ingestion keeps going, and may meet the
            # writer lock for the length of a build.
            _one_time_builds(store)

    def _one_time_builds(store) -> None:
        # Search-only indexes a populated library skipped at construction
        # (O(data), so never before the listener binds). A no-op after the
        # first boot; search still works without them.
        try:
            store.ensure_search_indexes()
        except Exception:  # noqa: BLE001 -- search still works without them
            logger.warning("Knowledge search index build failed", exc_info=True)
        # The one-time FTS re-index (format v1, CJK-segmented terms). Done here,
        # post-bind and off the loop, so the first keyword search finds the
        # index current; ~2.5 s of CPU on a 22k-item library. A no-op once done;
        # a writer-lock miss leaves it to the next reader.
        try:
            store.ensure_fts_index_current()
        except Exception:  # noqa: BLE001 -- the first search retries it
            logger.warning("Knowledge FTS index migration failed", exc_info=True)

    async def _knowledge_orphan_reclaim() -> None:
        try:
            await asyncio.to_thread(_reclaim_in_thread)
        except Exception:  # noqa: BLE001 -- hygiene must never take the gateway down
            logger.warning("Knowledge store orphan reclaim failed", exc_info=True)
        # The memory prebuild follows the knowledge maintenance rather than racing
        # it: both are O(data) CPU passes, and the one a session waits on should
        # not share the cores with the other. A task of its own: it can wait minutes
        # for memory preparation, which must not hold the jobs behind this one.
        task = asyncio.create_task(_memory_prebuild())
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

    async def _memory_prebuild() -> None:
        try:
            await _prebuild_memory_after_preparation(state)
        except Exception:  # noqa: BLE001 -- a warm-up must never take the gateway down
            logger.warning("Memory prebuild failed", exc_info=True)

    quiet_queue.run_when_quiet(state, quiet_queue.KNOWLEDGE_SWEEP, _knowledge_orphan_reclaim)


async def _prebuild_memory_after_preparation(
    state: DashboardState, *, wait_secs: float = 900.0, poll_secs: float = 1.0
) -> None:
    """Run the memory prebuild once memory preparation has finished, off the loop.

    Before preparation is ready every store read raises ``MemoryStartupUnavailable``,
    so a prebuild that ran then would warm nothing. The wait shields the shared
    preparation task, so cancelling this one never cancels recovery, and it ends on
    shutdown or after ``wait_secs``. A gateway with no
    context builder has nothing to build and takes no thread hop.
    """
    from kiro_crew.memory_startup import memory_prepared, memory_startup_preparing

    if getattr(state, "context_builder", None) is None:
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_secs
    while memory_startup_preparing() and not shutdown_event.is_set():
        remaining = deadline - loop.time()
        if remaining <= 0:
            logger.info("memory prebuild skipped: memory preparation is still running")
            return
        task = getattr(state, "memory_startup_task", None)
        wait = min(poll_secs, remaining)
        if task is None:
            await asyncio.sleep(wait)
            continue
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=wait)
        except asyncio.TimeoutError:
            continue
        except Exception:  # noqa: BLE001 -- the preparation reports its own failure
            break
    if shutdown_event.is_set() or not memory_prepared():
        return
    await asyncio.to_thread(_prebuild_memory_in_thread, state)


def _prebuild_memory_in_thread(state: DashboardState) -> None:
    """Build the default memory store's session-start reads, so restart's first sessions are warm.

    Read-only and embed-free (``memory_startup_prebuild``). Skipped when the
    gateway has no context builder or its memory has no vector store, and when the
    memory store cannot start: the session-start build reports that itself.
    """
    builder = getattr(state, "context_builder", None)
    if builder is None or shutdown_event.is_set():
        return
    try:
        store = builder.memory.vector_store
    except Exception:  # noqa: BLE001 -- an unavailable store is reported by its readers
        logger.debug("Memory prebuild skipped: memory store unavailable", exc_info=True)
        return
    if store is None:
        return
    from kiro_crew.memory_startup_prebuild import prebuild_startup_reads

    spent = prebuild_startup_reads(store, should_stop=shutdown_event.is_set)
    logger.info(
        "memory prebuild: %s",
        ", ".join(f"{name} {secs * 1000:.0f} ms" for name, secs in spent.items()) or "nothing",
    )


def _kick_otel_crew_log_subscriber(state: DashboardState) -> None:
    """Install the OTel usage export's crew-log subscription post-bind, off the loop.

    ``install_otel_crew_log_subscriber`` reads telemetry consent through
    ``get_recorder()``, and on an opted-in host the first ``get_recorder()`` builds
    the recorder synchronously: it imports the OTel SDK (about 57 ms) and writes the
    install id. Called inline between the bind and the ``KIROCREW_READY`` publish, that
    import and file write sit on the one ordered path the listener's readiness waits on
    (``no-new-work-on-gateway-boot-path``). So the install runs on a worker thread,
    the same shape as the ``_kick_*`` calls above it, and nothing is awaited in front
    of the publish.

    A no-op for a host with recording off (``telemetry.enabled`` false): the consent
    read returns, the thread finds nothing to subscribe, and the task ends. The bus
    subscription the install registers is a process-global write guarded by the bus's
    own lock, not loop-bound, so it is safe off the loop; a fold delivered before the
    subscription lands is simply not exported, which is the baseline the exporter
    already treats as its floor.
    """

    def _install_in_thread() -> None:
        from kiro_crew.metrics.crew_log_export import install_otel_crew_log_subscriber

        install_otel_crew_log_subscriber()

    async def _otel_crew_log_install() -> None:
        try:
            await asyncio.to_thread(_install_in_thread)
        except Exception:  # noqa: BLE001 -- telemetry must never take the gateway down
            logger.warning("OTel crew-log subscriber install failed", exc_info=True)

    task = asyncio.create_task(_otel_crew_log_install())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _register_own_host_warm(app: web.Application) -> None:
    """Start reading this machine's own addresses at boot, without waiting on it.

    The ssh self-target floor denies every IP literal until the address table
    is read.  Left to the first ssh check, that check is what starts the read
    and it sees the unpublished flag in the same instant, so the first IP-literal
    ssh of every process is refused.  This hook starts the read in a worker
    thread and returns at once: nothing is awaited in front of the listener
    (``no-new-work-on-gateway-boot-path``).  The netlink dump is a kernel-local
    read of about a millisecond, so it has published long before an agent's
    first command; until it does, the floor stays fail-closed.
    """

    async def _own_host_warm(_app: web.Application) -> None:
        task = asyncio.ensure_future(asyncio.to_thread(warm_own_host_names))
        _OWN_HOST_WARM_TASKS.add(task)
        task.add_done_callback(_own_host_warm_done)

    app.on_startup.append(_own_host_warm)


def _own_host_warm_done(task: "asyncio.Future[None]") -> None:
    """Drop the finished warm task and log a failure instead of raising it."""
    _OWN_HOST_WARM_TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("own-address read failed at startup", exc_info=exc)


def _kick_pinned_order_load(state: DashboardState) -> None:
    """Read the pinned-session order after the bind, as a tracked background task.

    Off the boot path (``no-new-work-on-gateway-boot-path``): the file is
    read after the listener accepts requests, and every writer reads it first
    if it has not landed (``chat_folders.ensure_pinned_order_loaded``).
    """
    task = asyncio.create_task(chat.load_pinned_order_after_listen(state))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
