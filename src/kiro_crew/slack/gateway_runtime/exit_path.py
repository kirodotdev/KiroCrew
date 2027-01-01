"""The process exit path.

The run marker's writer and self-clear, the signal handlers, the bounded cleanup of
every service, and the final exit.

Orchestrator fields read: ``_adaptive_controller``, ``_app_update_task``, ``_auto_migrate_task``,
``_background_tasks``, ``_channel_handles``, ``_channel_restart_tasks``, ``_listener``,
``_console_script_repair_task``,
``_dashboard_port``, ``_dashboard_runner``, ``_feature_video_task``, ``_force_exit_claimed``,
``_handler_tasks``,
``_inbound_replay_task``, ``_marker_clear_pending``, ``_marker_write_task``,
``_memory_repair_stop``, ``_memory_repair_task``, ``_memory_startup``,
``_model_download_task``, ``_profile_watch_task``, ``_sign_in_refresher_task``,
``_socket_client``, ``_test_mode``, ``_update_check_task``, ``cron_svc``, ``dashboard_state``,
``heartbeat_svc``, ``sessions``, ``subagent_mgr``, ``task_runner``.
Orchestrator fields written: ``_force_exit_claimed`` (by the signal-handler install),
``_ctrl_c_marking`` (by the first Ctrl-C), ``_overnight_yeses`` (by the stop before the
desktop app's overnight relaunch), ``_shutdown_step`` (by the bounded cleanup),
``_start_can_be_cut`` (by the exit).

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import contextlib
    import os
    import signal
    import threading

    from kiro_crew.slack.gateway import (
        GRACEFUL_SHUTDOWN_SECS,
        PERSISTENCE_DRAIN_GRACE_SECS,
        UPDATE_INSTALLER_STOP_SECS,
        Any,
        GatewayOrchestrator,
        _stop_session_environments,
        bind_refused_exit_code,
        drain_sign_in_refresher,
        flush_audit_queue,
        flush_audit_queue_before_hard_exit,
        listener_guard_exit_code,
        logger,
        persistence_lost_exit_code,
        platform_compat,
        registry,
        run_pre_exec_stops,
        shutdown_event,
        shutdown_exit_code,
        subprocess_executor,
        wait_for_unwinding_turns,
    )


async def _shutdown(self: GatewayOrchestrator) -> None:
    """Graceful cleanup of all services."""
    # ``_shutdown_and_exit`` runs this whole method under an ``asyncio.timeout_at``
    # deadline GRACEFUL_SHUTDOWN_SECS away, so this is that bound's deadline.
    graceful_deadline = asyncio.get_running_loop().time() + GRACEFUL_SHUTDOWN_SECS
    from kiro_crew.dashboard import crash_marks

    # First, before any record: a kill from here on is a planned exit, not a crash.
    await crash_marks.mark_planned_exit()
    # Before any service a task run uses is stopped (memory just below, then the
    # MCP broker and sessions): a step those stops break is the shutdown, not the
    # run failing, so the runner leaves every active run for the restart to resume.
    task_runner = getattr(self, "task_runner", None)
    if task_runner is not None:
        task_runner.begin_shutdown()
    # Next: a stop owns any apply in flight (cancelled here), and its build
    # child dies now rather than after the teardown below.
    platform_compat.cancel_wheel_applies_in_flight("shutdown")
    # Then, before anything spends the shutdown budget: start stopping the
    # update coordinator. An installer it runs (a non-managed-venv shape) gets SIGTERM so it can restore the
    # install it moved aside, and that rollback must finish before this
    # process exits (past the GRACEFUL_SHUTDOWN_SECS cap the process is
    # force-exited with the installer orphaned mid-write). The stop runs
    # alongside the steps below, which do not touch the install, and is
    # awaited before the handler and service teardown, bounded by
    # UPDATE_INSTALLER_STOP_SECS.
    update_task = self._update_check_task
    installer_tasks: set[asyncio.Task[Any]] = set()
    if update_task is not None:
        installer_tasks.add(update_task)
    installer_tasks = {task for task in installer_tasks if not task.done()}
    update_stop_deadline = asyncio.get_running_loop().time() + UPDATE_INSTALLER_STOP_SECS
    for task in installer_tasks:
        task.cancel()
    # An app update is drained, not cancelled: its copy runs in a worker thread
    # a cancel cannot stop, and cancelling the coroutine around it would run the
    # registry pipeline's checkout restore while that worker still reads the
    # checkout. The loop is told to start nothing new; one mid-apply is awaited
    # within the same budget and is never cancelled.
    app_update_drain: set[asyncio.Task[Any]] = set()
    app_update_task = self._app_update_task
    if app_update_task is not None and not app_update_task.done():
        from kiro_crew.apps import auto_update as _app_auto_update

        _app_auto_update.request_stop()
        if _app_auto_update.applying():
            app_update_drain.add(app_update_task)
        else:
            app_update_task.cancel()
    # Stop speculative session starts before anything below awaits. One still
    # debouncing would otherwise spawn an agent mid-teardown that close_all()
    # cannot see. They are awaited with the session teardown further down.
    eager_spawns: list[asyncio.Task[None]] = []
    if self.dashboard_state:
        from kiro_crew.dashboard.chat_runner import stop_eager_spawns

        eager_spawns = stop_eager_spawns(self.dashboard_state)
    if self.dashboard_state and self._dashboard_runner:
        # Before the first slow step: the page marks itself offline when its
        # socket closes, so it says so within about a second of the stop instead
        # of reading "online" while the teardown below runs and its reads start
        # failing. Nothing a person needs rides those sockets from here: a cut
        # turn saves its text as it unwinds and a notification is persisted
        # before it is pushed, so the page reads both back on reconnect. New
        # sockets are refused from now on (``ws.api_ws``); the late
        # ``close_all_ws()`` below still stops the flush loop and turn heartbeat.
        self._shutdown_step = "closing dashboard sockets"
        await self.dashboard_state.close_ws_for_shutdown()
    # Before the records and the save below: a chat built after them would miss both. The
    # chats not back yet stay in the open-tab registry for the next start.
    from kiro_crew.dashboard import tab_restore

    self._shutdown_step = "stopping the restore of the saved chats"
    await tab_restore.stop(self.dashboard_state)
    # The chats this stop cuts go to the last-stop record. `kirocrew resume`
    # resumes them, and the next boot does only when an update ran in between,
    # so a stop and start on one version never re-runs a turn on its own.
    # Recorded before the memory stop below can fail a turn in flight, and
    # rewritten by every stop (removed when no chat runs).
    from kiro_crew.dashboard import restart_resume

    # A stop the desktop app sent before its relaunch is a planned restart.
    restarting = getattr(self.dashboard_state, "_shutdown_is_restart", False) is True
    if self.dashboard_state:
        # A background job dies with the gateway's engines: its chat says so, saved below,
        # and the next start lists it. Read here too, while an idle chat still reads as
        # one: the steps below can fail a turn in flight. Before the chats' record, which
        # leaves out the cut turns this one saved (``saved_cut_wakes``).
        from kiro_crew.dashboard import interrupted_job_turns

        self._shutdown_step = "saving background jobs"
        await interrupted_job_turns.record_stop(self.dashboard_state, restart=restarting)
    self._shutdown_step = "recording running chats"
    await restart_resume.record_running_slots(self.dashboard_state, stop=not restarting)
    if restarting and getattr(self.dashboard_state, "_shutdown_is_overnight", False) is True:
        # The desktop app's overnight relaunch keeps the session yeses, as the in-place
        # overnight restart does: copied while the sessions are open, written at the end.
        from kiro_crew.dashboard import kept_session_yeses  # loaded with the dashboard

        self._overnight_yeses = kept_session_yeses.capture(self.dashboard_state, overnight=True)
    self._memory_repair_stop.set()
    if self._memory_repair_task is not None:
        self._shutdown_step = "stopping memory repair"
        self._memory_repair_task.cancel()
        await asyncio.gather(self._memory_repair_task, return_exceptions=True)
    if self._memory_startup is not None:
        self._memory_startup.stop()
    # Stop the boot-time inbound-spool notice pass before the transports it
    # sends through are closed. Nothing is lost by cancelling: an entry is
    # removed from disk only AFTER its notice is confirmed, so an entry cut
    # off mid-send is noticed again on the next start (at most one duplicate
    # line). Awaited with a small budget so a slow platform send cannot spend
    # the GRACEFUL_SHUTDOWN_SECS that saves active chat slots.
    replay = self._inbound_replay_task
    if replay is not None and not replay.done():
        self._shutdown_step = "stopping the inbound replay"
        replay.cancel()
        with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
            await asyncio.wait_for(replay, timeout=1.0)
    # Stop the governance profile watch for the same reason the refresher below is
    # stopped: no re-projection may start into a closing gateway. A rebuild already
    # running in its worker thread finishes on its own; this only stops new ones.
    profile_watch = self._profile_watch_task
    if profile_watch is not None and not profile_watch.done():
        self._shutdown_step = "stopping the profile watch"
        profile_watch.cancel()
        with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
            await asyncio.wait_for(profile_watch, timeout=1.0)
    # Stop polling the central policy source, so a fetch in flight cannot
    # install a ceiling into a context the rest of this teardown is dismantling.
    # The join budget is deliberately small: the thread waits on an Event, so
    # setting it wakes an idling refresher immediately and the join costs
    # nothing, while a refresher mid-fetch must not spend the shutdown budget
    # that saves active chat slots (this whole method runs under
    # GRACEFUL_SHUTDOWN_SECS). It is a daemon thread, so anything still running
    # after that dies at exit anyway.
    self._shutdown_step = "stopping the policy refresher"
    with contextlib.suppress(Exception):
        from kiro_crew.platform.policy_distribution import stop_refresher

        # ``stop_refresher`` JOINS a thread, which is a blocking call and must
        # not run on the event loop. Offloaded with its own deadline so a
        # refresher mid-fetch cannot eat the GRACEFUL_SHUTDOWN_SECS budget that
        # saves active chat slots; it is a daemon thread, so whatever is still
        # running after that dies at exit anyway.
        await asyncio.wait_for(asyncio.to_thread(stop_refresher, 0.5), timeout=1.5)

    # Disarm the loop-stall watchdog FIRST, before any of the teardown below.
    # close_all()/cancel_all() deliberately kill every kiro-cli child, which
    # is exactly the os.waitpid reaping burst that can wedge the loop for
    # >exit_after seconds. If the armed faulthandler dump-then-exit timer is
    # still live, that wedge would _exit(1) the process mid-shutdown — a clean
    # quit would look like a crash. The watchdog's own on_cleanup hook only
    # runs inside _dashboard_runner.cleanup(), which is gathered concurrently
    # with the reaping burst (too late), so we stop it explicitly here and
    # cancel the heartbeat that keeps re-arming it.
    if self.dashboard_state:
        wd = getattr(self.dashboard_state, "_loop_watchdog", None)
        if wd is not None:
            wd.stop()
        hb = getattr(self.dashboard_state, "_loop_heartbeat", None)
        if hb is not None:
            hb.cancel()

    # Save all active chat slots to history before shutdown
    if self.dashboard_state:
        from kiro_crew.dashboard.chat import save_all_slots_to_history

        # save_all_slots_to_history does synchronous per-slot file I/O that
        # takes the per-session cross-process lock; on the event loop a
        # contended session would raise HistoryLockTimeout (and a wedged
        # disk would block the loop). Offload to the bounded
        # subprocess_executor with a deadline so a slot's final save is
        # attempted off-loop and cannot stall the shutdown path.
        self._shutdown_step = "saving chat history"
        try:
            await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    subprocess_executor(),
                    save_all_slots_to_history,
                    self.dashboard_state,
                ),
                timeout=5.0,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "Dashboard slot save before shutdown did not finish within 5.0s; shutting down without it"
            )
        except Exception:
            logger.debug("Dashboard slot save before shutdown failed", exc_info=True)
        self.dashboard_state.file_indexes.stop_all()
        from kiro_crew.dashboard import background_stop_notices

        self._shutdown_step = "telling Slack threads about lost background jobs"
        await background_stop_notices.threads_told(self.dashboard_state)

    if installer_tasks or app_update_drain:
        self._shutdown_step = "stopping update work"
        remaining = update_stop_deadline - asyncio.get_running_loop().time()
        _done, pending = await asyncio.wait(
            installer_tasks | app_update_drain, timeout=max(0.0, remaining)
        )
        # An app update that outlives the budget is left running, never
        # cancelled: a cancel lands in the coroutine around the copy worker,
        # whose cleanup would restore the checkout while that worker still
        # copies from it. Left alone, it ends with the process, as a crash
        # during a pressed Update does.
        if pending:
            # Named, because the stuck task may be the update coordinator or
            # a dashboard-started policy apply; whoever chases an orphaned
            # install must be pointed at the right one.
            logger.warning(
                "Update work did not stop within %.0fs (%s); continuing shutdown",
                UPDATE_INSTALLER_STOP_SECS,
                ", ".join(sorted(task.get_name() for task in pending)),
            )

    # The general _background_tasks set is retention, not lifecycle ownership.
    # This task can own a dep_sync child plus pip/build descendants, so cancel
    # and await it explicitly while _check_console_script still has a live loop
    # on which to kill the process tree and perform its bounded reap.
    repair_task = self._console_script_repair_task
    if repair_task is not None and not repair_task.done():
        self._shutdown_step = "stopping the console-script repair"
        repair_task.cancel()
        await asyncio.gather(repair_task, return_exceptions=True)

    for t in list(self._handler_tasks):
        t.cancel()

    # Close AutoNudge admission before awaiting cancelled handlers. AutoNudge
    # deliberately re-raises cancellation only
    # AFTER its shielded persistence drain has reached durability, or after
    # the drain's post-cancellation window closes on a write that cannot
    # finish (gateway_shutdown_budget.PERSISTENCE_DRAIN_GRACE_SECS). Record
    # that outer cancellation here and propagate it at the end, so the
    # gateway's bounded wait keeps its cancellation/timeout contract.
    #
    # The drain runs as its own task on a budget of its own. Its
    # post-cancellation window opens only on a cancellation, so an uncut drain
    # on a wedged write would hold this method until the graceful bound itself
    # cut it, leaving the teardown below none of GRACEFUL_SHUTDOWN_SECS. It is
    # cut after one PERSISTENCE_DRAIN_GRACE_SECS window, or sooner when less than
    # one window would remain for the teardown once the drain's own window after
    # the cut closes. A cut made here is not the graceful bound, so the teardown
    # then runs inline under it.
    autonudge_shutdown_interrupted = False
    if self.autonudge_svc:
        self._shutdown_step = "draining AutoNudge"
        drain_task = asyncio.create_task(
            self.autonudge_svc.shutdown(), name="gateway-shutdown-autonudge-drain"
        )
        drain_budget = min(
            PERSISTENCE_DRAIN_GRACE_SECS,
            max(
                0.0,
                graceful_deadline
                - asyncio.get_running_loop().time()
                - 2 * PERSISTENCE_DRAIN_GRACE_SECS,
            ),
        )
        drain_cut = False
        try:
            await asyncio.wait({drain_task}, timeout=drain_budget)
            if not drain_task.done():
                drain_cut = True
                drain_task.cancel()
                logger.warning(
                    "AutoNudge drain still pending after %.1fs; cancelled it so the "
                    "gateway teardown can start",
                    drain_budget,
                )
                await asyncio.wait({drain_task})
        except asyncio.CancelledError:
            # The graceful bound (or an earlier cancellation): hand it to the
            # drain, which still waits only its post-cancellation window.
            autonudge_shutdown_interrupted = True
            drain_task.cancel()
            await asyncio.wait({drain_task})
        if drain_task.cancelled():
            if not drain_cut:
                autonudge_shutdown_interrupted = True
        elif autonudge_shutdown_interrupted:
            # Retrieved so it is not reported unretrieved; the remembered
            # cancellation is what this method propagates.
            drain_task.exception()
        else:
            drain_task.result()
    # After the drain, so a turn it delivers is still recorded; never raises or waits.
    from kiro_crew.dashboard import patrol_shadow

    patrol_shadow.stop()
    if not autonudge_shutdown_interrupted:
        autonudge_svc = self.autonudge_svc
        try:
            await self._stop_services_and_sessions(eager_spawns=eager_spawns)
            # Not in the finally: a raise or cut above keeps the step it happened in.
            self._shutdown_step = "settling AutoNudge writes"
        finally:
            if autonudge_svc:
                # A cut made above frees the teardown; it does not make the drained
                # work durable. Whatever it left in flight gets the rest of the
                # graceful budget before the hard exit that follows this method,
                # and is still named when the graceful bound cuts the teardown.
                await autonudge_svc.settle_admitted_writes(graceful_deadline)
        return
    # The absorbed cancellation was the graceful bound itself, or arrived
    # before it. Run the rest of teardown in its own task and wait only for
    # what remains of GRACEFUL_SHUTDOWN_SECS. The deadline is independent of
    # any one step accepting cancellation: at expiry the waiter cancels the
    # owned task and does not await it, so a step that swallows that cut cannot
    # turn the bound into an unbounded wait. The exit path's orphan sweep still
    # reaps the kiro-cli children.
    teardown_task = asyncio.create_task(
        self._stop_services_and_sessions(eager_spawns=eager_spawns),
        name="gateway-shutdown-teardown",
    )
    remaining = max(0.0, graceful_deadline - asyncio.get_running_loop().time())
    done, _pending = await asyncio.wait({teardown_task}, timeout=remaining)
    if teardown_task in done:
        await teardown_task
    else:
        teardown_task.cancel()
        logger.warning(
            "Gateway teardown after the AutoNudge drain reached the graceful "
            "shutdown deadline; the remaining steps were cut"
        )
    raise asyncio.CancelledError()


async def _stop_services_and_sessions(
    self: GatewayOrchestrator, *, eager_spawns: list[asyncio.Task[None]] | None = None
) -> None:
    """The teardown ``_shutdown`` runs once AutoNudge has drained.

    Cancelled handlers first, then cron and heartbeat, then the session, channel
    and dashboard closes with the MCP broker stop started beside them, one bounded
    wait for Owner approval records still being written, then the subagent store
    and memory startup those closes release and the unwinding dashboard turns. Only
    then is the closed AutoNudge service withdrawn from its process-wide singleton,
    then comes one prune of this home's unused skill views, and last the wait for
    the broker stop. ``eager_spawns`` are the
    speculative session starts ``_shutdown`` stopped before its first await;
    they are awaited here with the session closes.
    """
    # Drain handlers only after AutoNudge has closed admission and drained
    # every mutation that entered before closure. A handler
    # still running after cancellation may reach a closed mutation entry; the
    # shared mutation authorizer maps that expected shutdown refusal to 503. This
    # await is the first bounded teardown step so a removal that keeps absorbing
    # cancellation cannot prevent AutoNudge's drain from running.
    if self._handler_tasks:
        self._shutdown_step = "waiting for cancelled handlers"
        await asyncio.gather(*self._handler_tasks, return_exceptions=True)

    if self.cron_svc:
        from kiro_crew import cron as _cron_facade

        self._shutdown_step = "stopping cron"
        try:
            await self.cron_svc.stop()
        finally:
            # A pause landed by stop()'s own held-record flush scheduled a
            # notice on this loop; drain it bounded before the loop ends, as
            # the interrupt notices are, so a schedule's last word is not
            # cancelled with the process — in a finally, because a raising
            # stop() is exactly the exit that would otherwise destroy it. One
            # slower than the bound is cancelled, not left to die as "Task
            # was destroyed but it is pending" at loop close. The callback
            # itself is per-service (set_auto_pause_alert) and dies with it.
            pending = [f for f in getattr(self, "_auto_pause_alerts", ()) if not f.done()]
            if pending:
                await asyncio.wait(
                    [asyncio.wrap_future(f) for f in pending],
                    timeout=_cron_facade._INTERRUPT_ALERT_WAIT_SECS,
                )
                for fut in pending:
                    fut.cancel()
    if self.heartbeat_svc:
        self._shutdown_step = "stopping the heartbeat"
        self.heartbeat_svc.stop()
        await self.heartbeat_svc.wait_closed()

    # Channel MCP servers run in their own process groups: stop them here, or a
    # server would keep reading its chat app after the gateway is gone.
    from kiro_crew.channel_host.boot import stop_channel_host

    self._shutdown_step = "stopping channel hosts"
    await stop_channel_host(self)
    from kiro_crew.channel_host.auto_boot import stop_auto_events

    await stop_auto_events(self)
    if getattr(self, "_inbox_tasks", None):
        from kiro_crew.channel_host.inbox_worker import stop_inboxes

        await stop_inboxes(self)
    if wakes := getattr(self, "_wakes", None):
        await wakes.stop()
    # A no-op while it is off.
    import sys

    webhook_inbox = sys.modules.get("kiro_crew.dashboard.webhook_inbox")
    if webhook_inbox is not None:
        await webhook_inbox.stop_webhook_inbox()

    # Stop the pooled MCP gateway broker + its backends. gatewayd is
    # spawned with start_new_session (and no PR_SET_PDEATHSIG), so it and its
    # pooled MCP subprocesses would otherwise outlive a clean Kiro Crew exit.
    # The stop has a bound of its own, longer than the whole graceful budget, so
    # it runs beside the closes below and is awaited last, instead of spending
    # their share first. Its first step cancels the post-bind auto-share task: a
    # broker start that task is inside would otherwise land after this stop.
    broker_stop = asyncio.create_task(
        self._stop_mcp_broker_for_exit(), name="gateway-exit-mcp-broker-stop"
    )
    self._background_tasks.add(broker_stop)
    broker_stop.add_done_callback(self._background_tasks.discard)

    # Kill all ACP processes and close connections
    self._shutdown_step = "closing sessions, channels and the dashboard"
    cleanup_tasks: list = []
    if self._adaptive_controller is not None:
        # Reached only past a live controller, so the module is resident
        # already: this import is a dict lookup, never the load a
        # module-scope spelling puts on the boot path.
        from kiro_crew.adaptive import controller as adaptive_controller

        adaptive_controller.register(None)
        self._unwire_overload_health()
        cleanup_tasks.append(self._adaptive_controller.stop())
    if self.subagent_mgr:
        cleanup_tasks.append(self.subagent_mgr.cancel_all())
    if self.sessions:
        cleanup_tasks.append(self.sessions.close_all())
    if eager_spawns:
        cleanup_tasks.append(asyncio.gather(*eager_spawns, return_exceptions=True))
    if self._dashboard_runner:
        # Close WS connections first so handlers exit promptly
        if self.dashboard_state:
            await self.dashboard_state.close_all_ws()
        dashboard_runner = self._dashboard_runner
        app_stop = getattr(self.dashboard_state, "_app_shutdown_before_close", None)

        async def _close_dashboard_after_app_stop() -> None:
            # Backends stop first, while the audit route still answers: a routed backend's
            # SIGTERM drain posts its queued rows there. A stop that does not finish in the
            # bound (7 s of the 10 s graceful budget) keeps running, shielded, and the
            # listener closes; the cleanup hook waits for that same stop.
            if app_stop is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(app_stop()), timeout=7.0)
            await dashboard_runner.cleanup()

        cleanup_tasks.append(_close_dashboard_after_app_stop())
    if self._socket_client:
        cleanup_tasks.append(asyncio.wait_for(self._socket_client.close(), timeout=1.0))
    if getattr(self, "_slack_relay_door", None) is not None:
        from kiro_crew.slack.relay_inbound import close_relay_door

        close_relay_door(self)
    # A reconnect the config applier scheduled must not race the close below
    # by starting a fresh transport into a gateway that is going away.
    for restart in list(self._channel_restart_tasks):
        restart.cancel()
    cleanup_tasks.extend(registry.shutdown_tasks(self._channel_handles, timeout=2.0))
    # Cancel background model download if still in flight
    if self._model_download_task is not None and not self._model_download_task.done():
        self._model_download_task.cancel()
    # Cancel the feature-video transfer if still in flight
    if self._feature_video_task is not None and not self._feature_video_task.done():
        self._feature_video_task.cancel()
    # Cancel background auto-migration if still in flight
    if self._auto_migrate_task is not None and not self._auto_migrate_task.done():
        self._auto_migrate_task.cancel()
    # The update coordinator was stopped first (top of this method); the
    # dashboard's own check is cancelled here with the other tails.
    # The managed-venv applies cancelled at the top of this method get a
    # bounded grace to unwind, concurrently with the teardown above.
    cleanup_tasks.append(self._settle_update_work(self._update_check_task))
    from kiro_crew.dashboard.handlers.updates import _cancel_update_check

    cleanup_tasks.append(_cancel_update_check())

    if cleanup_tasks:
        await asyncio.gather(*cleanup_tasks, return_exceptions=True)
    # Drop the request limit gate, so a later gateway in this process installs its own.
    # A prompt that still waits there keeps its own reference and ends with its task.
    from kiro_crew.agent_sdk import request_limit

    request_limit.uninstall()

    # An approval answered just before this stop may still be on its way to the
    # Owner approval record, written by a task nothing else awaits; the hard exit
    # after this method would cut it and the next start would read the row as
    # expired. After the closes above, so no later answer can arrive. Bounded, and
    # it never raises; it returns at once when there is nothing to write.
    if self.dashboard_state:
        from kiro_crew.dashboard.crew_api_approvals import finish_writes_before_exit

        self._shutdown_step = "finishing approval writes"
        await finish_writes_before_exit(self.dashboard_state, PERSISTENCE_DRAIN_GRACE_SECS, "stop")

    # AFTER the gather, not beside cancel_all() above: cancel_all() is what stops
    # the runs that still write to the durable task queue, so closing the store
    # before it finishes would pull the connection out from under them. Off-loop,
    # because ``close()`` is synchronous and waits for the store's writer lock --
    # on the loop that stalls shutdown behind an in-flight executor write.
    if self.subagent_mgr:
        self._shutdown_step = "closing the subagent store"
        await asyncio.to_thread(self.subagent_mgr.close)

    self._shutdown_step = "stopping memory startup"
    await asyncio.to_thread(self._stop_memory_startup)

    # close_all() above ended every ACP session, so a dashboard turn that was
    # mid-reply is now unwinding, and it saves the text its user watched stream
    # before it ends; the hard exit after this method would beat the save. After
    # the closes, so the steps above keep their share of the shutdown deadline.
    self._shutdown_step = "waiting for cut turns"
    await wait_for_unwinding_turns(self.dashboard_state)
    # Keep the closed service reachable until every dashboard handler and
    # connection is gone. A slot close admitted during teardown must reach
    # the service's closed-admission refusal instead of silently treating a
    # missing singleton as "no loop" and persisting a resumable closed tab.
    # This method is shared by the normal and owned interrupted paths, so
    # both withdraw the singleton only after the same teardown boundary.
    if self.autonudge_svc:
        self.autonudge_svc._unpublish()
    # Last before the broker wait, as it is best-effort: a runtime whose kill
    # completed released its skill views, but each release prunes on a daemon
    # thread that the hard exit can cut, and a data home stopped and then deleted
    # has no next boot to drain them. One more prune, awaited and bounded by the
    # projection's own lock ceiling. Skipped in test mode like the boot drain, so
    # the offline E2E gate never touches the real agents directory.
    if not getattr(self, "_test_mode", False):
        from kiro_crew.agent_sdk.drivers import acp as acp_driver

        self._shutdown_step = "pruning skill views"
        await asyncio.to_thread(acp_driver.prune_skill_view_aliases_at_stop)
    # Shielded: a deadline cut ends this teardown, not the broker stop, which goes
    # on through the exit's own tail.
    self._shutdown_step = "stopping the MCP broker"
    await asyncio.shield(broker_stop)


def _write_marker_worker(self: GatewayOrchestrator, run_marker: Any, port: int) -> None:
    """Write the run marker; self-clear if shutdown flagged a clear.

    ``run_marker`` is the :mod:`kiro_crew.instances.run_marker` module,
    passed in by ``run()`` (which already imports it lazily) so this
    worker adds no import of its own. Runs on a ``to_thread`` worker.
    If graceful shutdown timed out waiting for this write, it sets
    ``_marker_clear_pending`` BEFORE clearing the marker itself — so
    whichever order the write and the shutdown-side clear land in, this
    thread re-clears its own late write. The clear lives in the same
    thread as the write (not an event-loop callback) because
    ``os._exit`` can beat any callback still queued on the loop.

    The clear here is ``clear_late_marker_write``, not ``clear_marker``,
    and the difference is what makes this thread safe to run at an
    arbitrary time. The shutdown-side clear holds the listener while it
    runs, so a location still identifies its owner; this thread may run
    after the listener is free and a replacement gateway has bound the
    port, where it does not. ``clear_late_marker_write`` therefore deletes
    no credential at all, so a replacement gateway's clients keep
    authenticating whatever this thread does, and it declines the marker
    files outright when the pid record names another process. Its own
    docstring states what that second scope does not reach: a late write
    of this generation rewrites the pid record, so marker files a landed
    late write produced are always removable.
    """
    try:
        # A test-mode gateway is a throwaway on a temp data home: its pointer would
        # land in the real home's run dir, and a killed one would leave it stale.
        run_marker.write_marker(port, publish_pointer=not getattr(self, "_test_mode", False))
        # After READY, off the boot path: until it lands, a CLI registry write
        # is refused, which is the safe side. Best-effort, it never raises.
        from kiro_crew.instances import registry_lock_peer

        registry_lock_peer.write_record(port)
    finally:
        if self._marker_clear_pending.is_set():
            try:
                if not run_marker.clear_late_marker_write(port):
                    logger.debug(
                        "Late run-marker self-clear declined for port %s: "
                        "the pid record names another gateway",
                        port,
                    )
            except Exception:
                logger.debug("Late run-marker self-clear skipped", exc_info=True)


def _install_shutdown_signal_handlers(self: GatewayOrchestrator) -> None:
    """Make a stop signal set the shutdown event, from early in the start on."""
    from kiro_crew.session import cleanup_orphaned_sessions

    # ── Signal handlers ──
    # Installed before the first agent, server or app backend process is started. A slow
    # step must not prevent Ctrl-C from setting the same event used by the authenticated
    # owner shutdown route; ``start_stop.py`` is what ends the start on it.
    loop = asyncio.get_running_loop()
    _shutting_down = False
    _repeat_term_logged = False
    # Set once, by the second signal, the moment it takes over the exit. From
    # then on the force-exit thread below is the ONLY thing that ends the
    # process: ``_shutdown_and_exit`` reads this before each of its own drains
    # and its own ``os._exit`` and parks instead, so the graceful exit the first
    # signal started can neither stop the gateway.log listener under the force
    # thread's SEL drain nor ``os._exit`` over its unwritten tail.
    force_exit_claimed = threading.Event()
    self._force_exit_claimed = force_exit_claimed

    def _force_exit() -> None:
        """The second signal's drains and exit, run on the ``kc-force-exit`` thread.

        Off the event loop because the drains block (SEL ``flush`` waits on a
        condition variable, the log drain joins the listener thread), and on a
        dedicated thread rather than the shared executor because a second
        Ctrl-C is the escape hatch for a shutdown stuck on wedged pool work.
        The thread is NOT a daemon: if the graceful coroutine unwinds out of
        ``run()`` anyway, interpreter shutdown joins this thread instead of
        killing it mid-drain, and its ``hard_exit`` then ends the process.

        Every step is bounded inside its own module and none may raise past
        here: a force exit must never be blocked by bookkeeping.
        """
        # SEL first, before the unbounded orphan sweep, so the audit tail queued
        # when the operator pressed Ctrl-C again is on disk whatever that sweep
        # does. Bounded by flush_audit_queue's own deadline; never creates the
        # singleton.
        flush_audit_queue()
        # The children the pre-exec stops would end (the app backends, the browser
        # harness, the instance tunnels) outlive an os._exit too: each owner's
        # blocking stop runs here, and the pre-exec stops on the loop meanwhile.
        # Ahead of the orphan sweep, whose wait for the session lock has no bound
        # of its own and would let the deadline fire before any of them started.
        from kiro_crew.pre_exec_stops import drain_queued_writes_blocking, run_force_exit_stops

        run_force_exit_stops(loop)
        # ``narrow_with_leaders=False`` so this path does exactly the work it
        # did before the recycled-pid change: killing leftover processes is
        # what it is for.
        try:
            cleanup_orphaned_sessions(narrow_with_leaders=False)
        except Exception:
            pass  # force exit must never be blocked by bookkeeping
        # os._exit skips atexit, so the writes still queued in memory -- the
        # session's log, trace spans, the member event log -- would die with the
        # process: drained as the graceful exit drains them, each bounded so a
        # wedged disk delays this exit, never holds it. Never raises.
        drain_queued_writes_blocking()
        # Again, for whatever the gateway audited while the sweep and those
        # drains ran (the graceful teardown is still going on the
        # loop). A no-op when nothing is queued. SEL BEFORE the gateway.log
        # tail, the order the graceful exit uses: draining gateway.log stops
        # its listener, and a SEL write failure would then log its "dropped N
        # events" line into a dead queue.
        flush_audit_queue()
        # os._exit skips atexit, so the log queue's drain hook never runs --
        # flush the queued gateway.log tail here, bounded so a wedged disk
        # cannot hang the force exit.
        try:
            from kiro_crew.cli_logging import _stop_log_queue_listener

            _stop_log_queue_listener(timeout=2.0)
        except Exception:
            pass  # force exit must never be blocked by logging
        platform_compat.hard_exit(0)

    def _mark_ctrl_c() -> None:
        # Ctrl+C on a foreground gateway is a stop the user chose, so the grants
        # kept across other exits end with it (``kept_grants``). Never raises.
        try:
            from kiro_crew import kept_grants

            kept_grants.mark_user_stop("ctrl_c")
        except Exception:
            logger.debug("Could not mark the Ctrl+C stop", exc_info=True)

    def _on_signal(sig: object) -> None:
        nonlocal _shutting_down, _repeat_term_logged
        # Before anything else, on every signal: a stop owns any apply in
        # flight (cancelled here), so its build child dies here, ahead of
        # any exit path.
        platform_compat.cancel_wheel_applies_in_flight("shutdown")
        if _shutting_down:
            if force_exit_claimed.is_set():
                # Single shot: a repeat signal while the force exit drains must
                # neither start a second drain nor exit over the unwritten tail.
                return
            if sig != signal.SIGINT:
                # A repeat SIGTERM is a stop request for a stop already under
                # way, not an operator's "force it": a service manager can
                # deliver two in one stop (an older unit's control-group kill
                # plus a forwarded one). Force-exiting on it would cut the
                # graceful shutdown short. The shutdown is bounded on its own,
                # the manager's stop timeout SIGKILLs past that, and Ctrl-C
                # (SIGINT) stays the escape. A hangup can come twice the same
                # way: the shell hands it on to its jobs, and the kernel sends
                # it again once that shell has exited.
                if not _repeat_term_logged:
                    _repeat_term_logged = True
                    logger.warning(
                        "Repeat %s ignored: graceful shutdown already running",
                        getattr(sig, "name", sig),
                    )
                return
            force_exit_claimed.set()
            # A Ctrl+C that forces a stop already under way (after a SIGTERM, or a
            # second Ctrl+C before the first one's mark was written) is still a
            # stop the user chose: the mark goes down on the exit thread first.
            user_chose = sig == signal.SIGINT

            def _exit() -> None:
                from kiro_crew.dashboard import crash_marks

                crash_marks.record_marker(crash_marks.PLANNED_EXIT_SUFFIX)
                if user_chose:
                    _mark_ctrl_c()
                _force_exit()

            # The backstop for a step that overruns its own bound (the orphan
            # sweep has none): the process ends at this deadline whatever the
            # force-exit thread is doing. Comfortably past the sum of the
            # drains' own bounds, so it never cuts a drain that is keeping to
            # its deadline. A daemon timer, so it holds nothing alive.
            deadline = threading.Timer(
                _FORCE_EXIT_DEADLINE_SECS, platform_compat.hard_exit, args=(0,)
            )
            deadline.daemon = True
            deadline.name = "kc-force-exit-deadline"
            drain_inline = False
            try:
                deadline.start()
                threading.Thread(target=_exit, name="kc-force-exit", daemon=False).start()
            except RuntimeError:
                # No thread could be started (the interpreter is finalizing or
                # out of threads). Drain inline: blocking the loop for the
                # drains' bounded time beats exiting over the audit tail.
                drain_inline = True
            # Only after the exit is started, and best-effort: the claim above
            # already turns every later signal away, so a closed stdout must not
            # stop this handler before the exit is under way. Says why the stop
            # is not instant, since a repeat Ctrl-C does nothing more.
            try:
                print(
                    "\n👻 Force exit! Saving the audit and log tail first "
                    f"(at most {_FORCE_EXIT_DEADLINE_SECS:.0f}s)…"
                )
            except Exception:
                pass  # force exit must never be blocked by output
            if drain_inline:
                _exit()
            return
        _shutting_down = True
        if sig == signal.SIGINT:
            # The mark is written on a thread of its own, off the loop, while the
            # shutdown starts; ``_shutdown_and_exit`` waits for it (bounded) before
            # ``os._exit``, which ends the process without waiting for anything.
            # SIGTERM is not a user stop: a service manager sends it on its own, at
            # a host reboot among others, and ``kirocrew stop`` marks its own stop
            # before it signals.
            try:
                marking = threading.Thread(target=_mark_ctrl_c, name="kc-ctrl-c-mark", daemon=True)
                marking.start()
            except RuntimeError:
                _mark_ctrl_c()  # no thread can start: mark inline
            else:
                self._ctrl_c_marking = marking
        shutdown_event.set()

    stop_signals = [signal.SIGINT, signal.SIGTERM]
    # A hangup (the terminal closing, a killed tmux session) stops the gateway
    # the way SIGTERM does, instead of ending it with no shutdown. Not while it
    # is ignored: a gateway started under ``nohup`` inherits that and keeps it
    # (``inherited_signal_ignores``). A staged start's own handler is replaced
    # here, as its one for SIGTERM is. Windows has no SIGHUP.
    hangup = getattr(signal, "SIGHUP", None)
    if hangup is not None and signal.getsignal(hangup) is not signal.SIG_IGN:
        stop_signals.append(hangup)
    for sig in stop_signals:
        try:
            loop.add_signal_handler(sig, _on_signal, sig)
        except NotImplementedError:
            # Windows ProactorEventLoop does not support add_signal_handler.
            # Fall back to signal.signal so shutdown_event still gets set. No
            # other process can send SIGTERM there, but the account-change stop
            # raises it in this one, and unhandled it ends the process at once.
            def _fallback(signum: int, _frame: object) -> None:
                try:
                    loop.call_soon_threadsafe(_on_signal, signal.Signals(signum))
                except RuntimeError:
                    _on_signal(signal.Signals(signum))  # loop already closed

            try:
                signal.signal(sig, _fallback)
            except (ValueError, OSError):
                pass  # not in main thread
        except (RuntimeError, ValueError):
            # Not in main thread (e.g. pytest-xdist worker) — skip.
            pass


async def _shutdown_and_exit(
    self: GatewayOrchestrator, watchdog: asyncio.Future | None = None
) -> None:
    """Use the same bounded cleanup for early owner stop and normal shutdown."""
    from kiro_crew.session import cleanup_orphaned_sessions

    self._start_can_be_cut = False  # ``run`` can reach here itself, and this must finish

    # Best-effort, like the force exit's line: a gateway detached from a terminal
    # that has since closed fails every write to stdout, and that must not stop
    # the shutdown before its drains and its exit.
    try:
        print("👻 Shutting down…")
    except Exception:
        pass  # the shutdown must never be blocked by output

    # Exit status for the os._exit below. 0 for an operator stop (SIGTERM,
    # `systemctl stop`, Ctrl-C) so a restart-on-failure supervisor leaves
    # the gateway down as asked. Non-zero when one of the self-initiated
    # shutdowns below set the event: that shutdown exists ONLY to be
    # restarted, and a supervisor with `Restart=on-failure` semantics never
    # relaunches an exit 0, and an older unit file may lack `Restart=always`,
    # leaving the gateway down.
    # The first term, the stale-asset watchdog's, is 0 in every state: that
    # watchdog never sets the event (see shutdown_exit_code).
    #
    # The listener guard is one self-initiated shutdown: it set the
    # event because the TCP listener died and could not be rebound, so the
    # process was alive but unreachable. That state must never be an
    # exit 0 either -- the supervisor has to relaunch it.
    # BOTH guards, because either can be the one that gave up. The second
    # loopback family's guard normally degrades instead of exiting, but it
    # escalates to this exit when its sidecar can be neither removed nor
    # blanked -- a live credential readable for an address nothing holds --
    # and reading only the primary would turn that escalation into an exit 0
    # the supervisor does not relaunch.
    #
    # The persistence watchdog is a second self-initiated shutdown: it set
    # the event because the data home stopped persisting after a healthy
    # boot (a seccomp filter inherited from a torn-down sandbox turning
    # file opens into ENOSYS). That cannot be cured in-process, so it must
    # exit non-zero too for the supervisor to relaunch a fresh process.
    #
    # A refused bind address is a third: the policy refuses the address
    # the gateway listens on and the in-app restart could not run, so a relaunch is
    # what binds the address the policy permits.
    #
    # Saved chats that could not be restored are a fourth: the gateway never got to its
    # schedules and channels, and the next start tries the chats again.
    from kiro_crew.dashboard import tab_restore

    exit_code = (
        shutdown_exit_code(watchdog)
        or persistence_lost_exit_code(getattr(self, "_persistence_watchdog_task", None))
        or listener_guard_exit_code(getattr(self.dashboard_state, "_listener_guard", None))
        or listener_guard_exit_code(
            getattr(self.dashboard_state, "_secondary_listener_guard", None)
        )
        # The same guards, for a staged start cut before it had a dashboard state.
        or (first.exit_code() if (first := getattr(self, "_listener", None)) is not None else 0)
        or bind_refused_exit_code(self.dashboard_state)
        or tab_restore.failed_exit_code(self.dashboard_state)
    )

    # Drop this gateway's run-marker BEFORE _shutdown() releases the
    # listener: once the port is free a replacement gateway can bind it
    # and publish its own marker + credential, which this clear would
    # then delete (clear_marker is unconditional — consumers verify
    # ownership on read, but deleting the successor's credential 403s
    # its clients). The clear itself is best-effort; a stale marker is
    # harmless — the next startup overwrites it. The wait for the
    # in-flight write is bounded so a stalled write cannot eat into the
    # graceful-shutdown deadline below (which saves active slots). On
    # timeout the detached writer thread may still republish the marker
    # after the clear, so _marker_clear_pending is set FIRST: the
    # writer thread (see _write_marker_worker) then re-clears its own
    # late write in the same thread, with no event-loop callback that
    # os._exit could beat. TimeoutError and a failed write are both
    # caught HERE (not by the outer except) so they still fall through
    # to the clear.
    # The clear itself is filesystem work -- unlinking the marker, the pid and
    # start sidecars, and every credential sidecar the listeners published --
    # so it is offloaded rather than run on the loop. It is AWAITED, not
    # queued, because the ordering above is the point: the clear has to land
    # before _shutdown() frees the listener. An awaited thread also cannot be
    # beaten by os._exit the way a loop callback can.
    try:
        from kiro_crew.instances import run_marker

        if self._dashboard_port:
            if self._marker_write_task is not None:
                try:
                    await asyncio.wait_for(
                        self._marker_write_task,
                        timeout=_MARKER_WRITE_WAIT_SECS,
                    )
                except asyncio.TimeoutError:
                    self._marker_clear_pending.set()
                    logger.warning(
                        "Run-marker write did not finish within %ss; "
                        "clearing marker without waiting",
                        _MARKER_WRITE_WAIT_SECS,
                    )
                except Exception:
                    logger.debug(
                        "Run-marker write failed; clearing anyway",
                        exc_info=True,
                    )
            await asyncio.to_thread(run_marker.clear_marker, self._dashboard_port)
    except Exception:
        logger.debug("Gateway run-marker clear skipped", exc_info=True)

    # The sign-in tick drains alongside the graceful shutdown, inside the
    # same budget: an in-flight renewal finishes and persists the rotated
    # refresh credential instead of being cut off by os._exit below.
    _sign_in_drain = asyncio.create_task(drain_sign_in_refresher(self._sign_in_refresher_task))
    # Remote session environments stop with the gateway that drives them, in
    # parallel with the graceful shutdown and under their own ceiling.
    _env_stop = asyncio.create_task(_stop_session_environments())
    # Closed before the stop starts: a renewal admitted during it could find the
    # drain's budget spent and be cut between the provider's answer and the vault.
    from kiro_crew.connections import renewal_tasks

    renewal_tasks.close_renewals()
    _renewal_drain = asyncio.create_task(renewal_tasks.drain_renewals())
    # ``_shutdown`` writes each step's name to ``_shutdown_step`` as the step
    # starts, so the warning below says which step the stop was in when its
    # budget ran out or it raised. The deadline's step is read in the loop pass
    # that cuts the stop, before the cut task resumes: a step that absorbs the
    # cut can return, or let later steps rename ``_shutdown_step``.
    self._shutdown_step = "starting"
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + GRACEFUL_SHUTDOWN_SECS
    deadline_step = self._shutdown_step

    def _read_deadline_step() -> None:
        nonlocal deadline_step
        deadline_step = self._shutdown_step

    deadline_read = loop.call_at(deadline, _read_deadline_step)
    graceful_bound = asyncio.timeout_at(deadline)
    error: Exception | None = None
    try:
        async with graceful_bound:
            await self._shutdown()
    except Exception as exc:
        error = exc
    finally:
        deadline_read.cancel()
    elapsed = loop.time() - started
    # Only the bound's own expiry is a timeout: a TimeoutError a step raised
    # before it (a lock or pool wait giving up) is an error like any other.
    if graceful_bound.expired() and deadline_step == "stopping the MCP broker":
        # Every other step is done. The broker's own bound is longer than this
        # one, and its stop is shielded, so it goes on beside the steps below.
        logger.info("MCP broker still stopping after %.1fs; the exit goes on beside it", elapsed)
    elif graceful_bound.expired():
        logger.warning(
            "Graceful shutdown timed out after %.1fs in step %r — force exiting",
            elapsed,
            deadline_step,
            # A cut's chain ends at the await it landed in and holds an error it
            # replaced; an error raised after an absorbed cut is logged as raised.
            exc_info=error,
        )
    elif error is not None:
        logger.warning(
            "Graceful shutdown failed after %.1fs in step %r — force exiting",
            elapsed,
            self._shutdown_step,
            exc_info=error,
        )
    # A Connection's renewal in flight reaches its vault write. Drained beside the
    # graceful stop, so it adds nothing to a shutdown that used its whole budget.
    await _renewal_drain
    await _sign_in_drain
    await _env_stop
    try:
        from kiro_crew.dashboard.mate_thread_wakes import drain_pending_writes

        await drain_pending_writes(self.dashboard_state)
    except Exception:  # noqa: BLE001 - shutdown continues after the bounded drain
        logger.warning("Pending worker reports could not be drained", exc_info=True)
    # The app backends this gateway spawned. The dashboard's cleanup hook stops
    # them, but the web server runs that hook only after its in-flight requests
    # drain, so a graceful shutdown that ran out of time may never have reached
    # it, and os._exit below would leave each backend and its sandbox tree
    # running. A sweep that already ran left nothing tracked, so this returns at
    # once. Bounded by the sweep's own budget. Imported here, not at module
    # scope: AUTOSDE's no-new-work-on-gateway-boot-path rule asks for an
    # optional subsystem's import to be gated.
    try:
        from kiro_crew.apps.hooks_integration import stop_spawned_backends_at_exit

        await stop_spawned_backends_at_exit()
    except Exception:  # noqa: BLE001 - shutdown must not raise
        logger.warning("stopping app backends at exit failed", exc_info=True)

    try:
        print("👻 Goodbye!")
    except Exception:
        pass  # the shutdown must never be blocked by output
    # Kill any kiro-cli processes that survived graceful shutdown.
    # Off-loop: still inside the orchestrator coroutine here.
    #
    # The one call site that asks for the leaders narrowing. Nothing spawns a
    # session by this point, so the sweep is not racing a mapping publisher.
    await asyncio.to_thread(cleanup_orphaned_sessions)
    # Shared Crew per-principal slices. The dashboard's cleanup hook releases
    # them, but a graceful shutdown that ran out of time never reaches it, and
    # os._exit below skips it. The runtimes are gone by now, so their scopes
    # are empty; a release that already ran leaves nothing to do here. Bounded
    # like the drains below.
    try:
        from kiro_crew.shared_crew.admission_gate import shutdown_cleanup

        await asyncio.wait_for(shutdown_cleanup(), timeout=6.0)
    except Exception:  # noqa: BLE001 - shutdown must not raise
        logger.debug("shared crew slice release at exit failed", exc_info=True)
    # The supervised children a dashboard cleanup hook stops: the browser harness
    # daemon with its browser and worker, the instance tunnels, the sleep
    # inhibitor. A graceful shutdown that ran out of time never reached those
    # hooks, and os._exit below would leave each child running under PID 1. Each
    # owner registers the same stop with the pre-exec seam at startup and
    # unregisters it once its cleanup hook has stopped the child, so after a
    # shutdown that did reach the hooks only stops that are safe to repeat are
    # left. Bounded inside the seam, which never raises.
    await run_pre_exec_stops(occasion="exit")
    # The skill-usage ledgers debounce their writes to one per 60 s, and their
    # flush thread is a daemon: a hit accepted inside that window lives only in
    # memory, and os._exit below kills it. Flush them here, off-loop and
    # bounded, so a restart or upgrade keeps the ranking signal it just earned.
    try:
        from kiro_crew import skill_usage

        if not await asyncio.wait_for(
            asyncio.to_thread(skill_usage.flush_all_for_shutdown),
            timeout=skill_usage.SHUTDOWN_FLUSH_SECS,
        ):
            logger.warning("the skill-usage ledger did not fully flush before exit")
    except Exception:  # noqa: BLE001 - shutdown must not raise
        logger.debug("the skill-usage ledger flush failed during shutdown", exc_info=True)
    # The writes still queued in memory -- the session's log, trace spans and the
    # member event log -- for EVERY gateway mode. The dashboard registers its own
    # cleanup hook for the session's log, but a mode that builds no dashboard app --
    # slack-only is the plain case -- never runs one, and os._exit below skips
    # atexit, so without this each queue dies with the process. What they hold is
    # the last thing each session did and the newest transitions -- a patrol stop,
    # a slot close -- exactly what a reader looks for after a restart. The in-place
    # restart drains the same queues through the same helper before its exec.
    from kiro_crew.pre_exec_stops import drain_queued_writes

    await drain_queued_writes(occasion="exit")
    # This is a hard exit too: os._exit skips atexit, so the log queue's
    # drain hook never runs here either. Without this the whole shutdown
    # tail is lost -- including the graceful-shutdown deadline warning
    # logged a few lines up, the one record a stuck-shutdown post-mortem
    # actually needs. Bounded and off-loop so a wedged disk cannot delay
    # the exit (see drain_log_queue_before_hard_exit).
    #
    # Flush SEL BEFORE the gateway.log tail (the order slack/events_slash.py uses):
    # draining gateway.log first stops its listener, and a SEL write failure
    # then logs its "dropped N events" line into a dead queue, so the audit
    # loss would leave no trace.
    #
    # A second signal may have taken the exit over by now (or does so during
    # either drain). Its thread then owns both drains and the exit, so this
    # path parks before each of them instead of racing it: see
    # _park_if_force_exit_claimed.
    from kiro_crew.cli_logging import drain_log_queue_before_hard_exit

    await self._park_if_force_exit_claimed()
    await flush_audit_queue_before_hard_exit()
    await self._park_if_force_exit_claimed()
    await drain_log_queue_before_hard_exit()
    # Marked once every teardown step above has returned: a teardown that wedges
    # and is then killed never gets here, so its header-only dump is kept as the
    # trace of that death. Bounded, so a stalled data home cannot hold the exit,
    # and before the last park, so a force exit claimed meanwhile still owns it.
    from kiro_crew.dashboard import crash_dump_store

    await crash_dump_store.mark_clean_exit()
    # A Ctrl+C's user-stop mark is written on its own thread; bounded against a stalled disk.
    marking = getattr(self, "_ctrl_c_marking", None)
    if marking is not None:
        await asyncio.to_thread(marking.join, _CTRL_C_MARK_WAIT_SECS)
    if self.dashboard_state:
        from kiro_crew.dashboard import kept_session_yeses  # loaded with the dashboard

        yeses = getattr(self, "_overnight_yeses", None)
        await kept_session_yeses.save_with_wake_marks(self.dashboard_state, yeses)
    await self._park_if_force_exit_claimed()
    os._exit(exit_code)


async def _park_if_force_exit_claimed(self: GatewayOrchestrator) -> None:
    """Return at once, unless the second signal has taken the exit over; then never.

    Once ``_on_signal``'s force-exit thread owns the exit, this coroutine must
    not reach its own drains or ``os._exit``: ``os._exit`` here would cut the
    force thread's SEL and gateway.log drains mid-write. Returning would be as
    bad: ``_shutdown_and_exit`` is the last statement of ``run()``, so the
    coroutine unwinding out of it lets ``asyncio.run()`` finish and the
    interpreter start shutting down underneath the drain. So it waits on a
    future nothing resolves and keeps the loop alive, and the force thread's
    ``hard_exit`` is what ends the process. That thread is bounded by its own
    deadline timer, so this wait cannot outlive it.

    Read and acted on with no ``await`` in between, on the loop thread that
    runs ``_on_signal`` too, so a signal cannot land between the check and the
    step it guards.
    """
    claimed = getattr(self, "_force_exit_claimed", None)
    if claimed is None or not claimed.is_set():
        return
    await asyncio.get_running_loop().create_future()


# Budget for awaiting the in-flight run-marker write during shutdown. Bounded
# so a stalled write can never eat into GRACEFUL_SHUTDOWN_SECS (which saves
# active slots) — the marker is best-effort, the slot save is not.
_MARKER_WRITE_WAIT_SECS = 5.0

# The second-signal force exit's backstop: the process ends this long after the
# second signal whatever the ``kc-force-exit`` thread is doing. Past the sum of
# that thread's own bounds -- two SEL flushes (``_HARD_EXIT_FLUSH_TIMEOUT_SECS``,
# 3 s each), the session log's drain (about 7 s), the trace span flush
# (``EXIT_FLUSH_SECS``, 5 s), the member event-log drain (``SHUTDOWN_DRAIN_SECONDS``,
# 5 s), the Slack post record's drain (``sent_log.SHUTDOWN_DRAIN_SECONDS``, 2 s) and
# the gateway.log drain (2 s) -- and the stops before them, about 11 s: the
# pre-exec stops' own bound plus a margin, with the app backend sweep (4 s for
# launches to settle, then 6 s) running inside it. With room for the orphan
# sweep, which has no bound of its own, so it only ever cuts a step that has
# overrun.
_FORCE_EXIT_DEADLINE_SECS = 45.0
#: How long the first Ctrl+C waits for its user-stop mark before the stop starts.
_CTRL_C_MARK_WAIT_SECS = 5.0
