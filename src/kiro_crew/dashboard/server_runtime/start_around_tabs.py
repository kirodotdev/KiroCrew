"""What the start runs around the restore of the saved chats.

:func:`_run_start_passes` is the work between the chats on screen and all the others: the
passes that can still change a Bot's or a channel's chat, and the memory preparation, which
must follow them. :func:`_start_beside_tabs` is the work that then shares the CPU and the
disk with the restore of the other chats. :func:`_start_after_tabs` is the work that needs
every chat back, or that would take the CPU and the disk their restore needs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        DashboardState,
        KiroCrewConfig,
        _converge_channel_transcripts,
        _dispatch_healthy_boot_marker,
        _kas_bundle,
        _kick_app_backend_backstop,
        _kick_app_start,
        _kick_builtin_adoption_staging,
        _kick_connections_warm_scavenge,
        _kick_display_verdicts,
        _kick_driver_removal,
        _kick_interrupted_update_sweep,
        _kick_kiro_cli_carry_over,
        _kick_knowledge_orphan_reclaim,
        _kick_local_decision_model,
        _kick_otel_crew_log_subscriber,
        _kick_owner_only_sweep,
        _kick_session_search_index,
        _spawn_watchdog_reasons,
        cautious_boot,
        handlers,
        logger,
        migrate_existing_crewmates,
    )


async def _run_start_passes(
    state: DashboardState,
    cfg: KiroCrewConfig,
    schedule_memory_preparation: Callable[[DashboardState], asyncio.Task[None] | None] | None,
) -> None:
    """The passes the restore of the Bots' and the channels' chats waits for.

    They run alone: with a thread per job of the start beside them, they take twice as long.
    The jobs follow them (:func:`_start_beside_tabs`), and join passes that take longer than
    ``tab_restore.JOBS_HOLD_S``: a page of an app waits for one of these jobs.
    """
    from kiro_crew.dashboard import tab_restore

    late = asyncio.get_running_loop().call_later(tab_restore.JOBS_HOLD_S, _start_beside_tabs, state)
    try:
        # Converge leftover channel transcript copies BEFORE the restores read them.
        await tab_restore.run_pass(
            state, "merging channel transcripts", _converge_channel_transcripts(state)
        )

        # Move every existing crewmate still bound to an agent onto its worker and
        # its own file, carrying that agent's kit, so the product never carries two
        # kinds of crewmate at once. Additive and idempotent (see
        # mate_config_migration.py), so a failure here is logged and left for the
        # next boot rather than blocking startup.
        # The move is one way: nothing undoes it.
        async def _move_the_bots() -> None:
            try:
                await asyncio.to_thread(migrate_existing_crewmates, cfg)
            except Exception:
                logger.warning("bot-owned-config migration failed", exc_info=True)

        await tab_restore.run_pass(state, "moving the Bots onto their own files", _move_the_bots())

        # Each Bot made before ``bot_id`` gets one now, not at its first subscribe: one
        # write for all, none when no Bot is missing one. A Bot whose lost ``bot_id`` still
        # owns rows is left as it is (``channel_host/bot_id.py``). Idempotent; a failure is
        # logged and left for the next start or subscribe.
        async def _give_bot_ids() -> None:
            from kiro_crew.channel_host import bot_id

            try:
                await asyncio.to_thread(bot_id.give_each_bot_one, bot_id.owned_addresses)
            except Exception:
                logger.warning("giving each Bot its bot_id failed", exc_info=True)

        await tab_restore.run_pass(state, "giving each Bot its bot_id", _give_bot_ids())

        # Each folder whose Default agent holds a crewmate's label is named in one
        # notice: once per data home, after the socket is up; never raises.
        from kiro_crew.dashboard.chat_folders_records import migrate_folder_member_labels

        await tab_restore.run_pass(
            state, "naming the folders of a Bot", migrate_folder_member_labels(state, cfg)
        )

        # After the Bot pass: the preparation moves schedules onto the member ids that pass
        # creates. Beside the restore of the other chats, not after it: a turn waits for this
        # task, and for nothing else of the start.
        if schedule_memory_preparation is not None:
            state.memory_startup_task = schedule_memory_preparation(state)
    finally:
        # A start that stops here starts none of the jobs.
        late.cancel()
    _start_beside_tabs(state)


def _start_beside_tabs(state: DashboardState) -> None:
    """Start the jobs of the start that need no chat, once. Never waits for them.

    Not at the accept: with a thread per job running, the read of the one chat a person
    waits for takes several times as long.
    """
    from kiro_crew.dashboard import tab_restore

    if not tab_restore.let_jobs_start(state):
        return
    # Let the enabled apps start. Nothing here waits for them, and what needs a running app
    # asks for it, and waits, in apps.boot_start.
    _kick_app_start(state)
    _kick_builtin_adoption_staging(state)
    _kick_interrupted_update_sweep(state)
    _kick_app_backend_backstop(state)
    _kick_connections_warm_scavenge(state)
    _kick_local_decision_model(state)
    _kick_display_verdicts(state)
    _kick_kiro_cli_carry_over(state)
    # The OTel usage export's own subscription to the crew-log bus, gated on telemetry
    # consent rather than on the crew-log flag: a no-op when
    # ``telemetry.enabled`` is off, so a host that turned recording off installs no
    # subscriber and sends nothing. Kicked as a tracked task off the loop, not called
    # inline: on an opted-in host the first ``get_recorder()`` the install reaches
    # builds the recorder synchronously (SDK import plus the install-id write). See
    # ``maintenance._kick_otel_crew_log_subscriber``.
    #
    # WHAT THE GATE DOES NOT COVER, said plainly: the usage FOLDS themselves are
    # members of the crew log's own ``_FOLDS``, so they advance in the eager worker's
    # pass and are written into the savepoint on every host that keeps a crew log,
    # consent or none. That cost is a handful of integers per session and the enum
    # ``otel_usage`` folds an agent name down to; only the egress is behind the
    # consent flag. See ``crew_log_export.install_otel_crew_log_subscriber``.
    _kick_otel_crew_log_subscriber(state)
    # Remove the hosts apps launched once their lifetime passes (``ctx.hosts``). The first
    # pass waits two minutes.
    from kiro_crew.dashboard import cloud_app_hosts_sweep

    cloud_app_hosts_sweep.start(state)


def _start_after_tabs(state: DashboardState) -> None:
    """Start what the server runs once the last saved chat is back. Never waits for it.

    Work whose cost grows with the home, or that starts a child per MCP server, waits for
    the chats: run beside the restore it takes the CPU and the disk the restore needs, and
    the person waits for the sum of both. What nobody waits for then takes its turn once
    the first page has gone quiet.
    """
    # Tell, once, why the loop watchdog held or ended the previous gateway: after the
    # restore, so the chats the records name have their slots again.
    _spawn_watchdog_reasons(state)

    # Crew Mode's start pass (learn closed roots, move roots onto a conductor an
    # update changed) and its retry of busy roots, now that the restore has rebuilt
    # the slot set it reads. The dashboard alone starts it: a headless gateway
    # restores no slots, so it would have nothing to move and a name to misrecord.
    from kiro_crew.dashboard import crew_mode_migration, quiet_queue

    # Each task here is held in state._background_tasks: the loop keeps only a weak
    # reference to a task, so a dropped one can be garbage-collected before it finishes.
    _crew_task = asyncio.create_task(crew_mode_migration.run(state))
    state._background_tasks.add(_crew_task)
    _crew_task.add_done_callback(state._background_tasks.discard)

    # Dispatched workers the stop cut short go on by themselves (worker_recovery).
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.dashboard.worker_recovery import resume_after_start

        _recover_task = asyncio.create_task(resume_after_start(state))
        state._background_tasks.add(_recover_task)
        _recover_task.add_done_callback(state._background_tasks.discard)

    # A crewmate the start's Bot pass moved tells its user once, in its own
    # thread; a thread not open yet is offered it at its next turn end. Then the
    # worker reports a busy, stopped or paused Bot had not been given before the
    # last stop are delivered, each once, after any notice its thread is owed.
    from kiro_crew.dashboard.mate_thread_wakes import offer_notices_then_restore_reports

    _notice_task = asyncio.create_task(offer_notices_then_restore_reports(state))
    state._background_tasks.add(_notice_task)
    _notice_task.add_done_callback(state._background_tasks.discard)

    quiet_queue.start(state)
    _kick_session_search_index(state)
    # The knowledge store's writer-locked orphan sweep.
    _kick_knowledge_orphan_reclaim(state)
    # The data home's owner-only mode repair, and what is left of the old desktop driver.
    _kick_owner_only_sweep(state)
    _kick_driver_removal(state)

    # The probe spawns a handshake subprocess per configured MCP server, so under
    # cautious boot it gets its own launch window instead of landing on top of the
    # app backends. The task waits for that window; the start does not.
    async def _probe_mcp_servers() -> None:
        await cautious_boot.pause_before("MCP server probe")
        if runtime_fabric_on():
            from kiro_crew.dashboard.cautious_boot_fabric import person_goes_first

            await person_goes_first(state, handlers._bg_mcp_probe)
            return
        await handlers._bg_mcp_probe(state)

    probe_task = asyncio.create_task(_probe_mcp_servers())
    state._background_tasks.add(probe_task)
    probe_task.add_done_callback(state._background_tasks.discard)

    # Engine guarantee: a start with no engine for this pin installs it.
    _engine_task = asyncio.create_task(asyncio.to_thread(_kas_bundle.ensure_engine_at_startup))
    state._background_tasks.add(_engine_task)
    _engine_task.add_done_callback(state._background_tasks.discard)

    # Tells the NEXT boot that this instance got the whole startup battery away, the
    # probe above included, so a stall after that does not implicate the battery.
    _dispatch_healthy_boot_marker(state, after=probe_task)
    # Chats a planned in-app restart cut off resume once the loop is serving.
    from kiro_crew.dashboard.restart_resume import schedule_resume_after_restart

    schedule_resume_after_restart(state)
