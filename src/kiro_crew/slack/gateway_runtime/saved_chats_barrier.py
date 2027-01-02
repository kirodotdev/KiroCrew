"""The one barrier between a gateway that answers and the work it does without a person.

``start_dashboard`` returns, and the gateway says ready, once the chats on screen are back.
``_wait_for_saved_chats`` then holds ``run`` until the startup restore is over
(:mod:`kiro_crew.dashboard.tab_restore`), so no schedule, loop, channel, sub-agent or update
meets a chat that has no slot yet, and none of them competes with the restore. A stop asked
for meanwhile ends the wait; a restore that failed ends the gateway, with an exit status that
has a service manager start it again.

Orchestrator fields read: ``_background_tasks``, ``_cfg``, ``_mcp_launch_approval_ready``,
``_no_dashboard``, ``_test_mode``, ``dashboard_state``, ``subagent_mgr``.
Orchestrator fields written: ``_mcp_auto_share_task``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import sys

    from kiro_crew.slack.gateway import (
        GatewayOrchestrator,
        _start_coder_retention,
        live,
        logger,
        shutdown_event,
    )


async def _wait_for_saved_chats(self: GatewayOrchestrator) -> bool:
    """Wait until every saved chat is back. False once the gateway has been stopped instead."""
    from kiro_crew.dashboard import tab_restore

    ended = await tab_restore.wait_until_over(self.dashboard_state, shutdown_event)
    if ended == tab_restore.DONE:
        return True
    if ended == tab_restore.FAILED:
        logger.critical("The saved chats could not be restored: stopping, for a new start")
        try:
            print(
                "❌ The saved chats could not be read, so Kiro Crew stops. No chat is lost. "
                "gateway.log says which file, and the next start tries again.",
                file=sys.stderr,
            )
        except Exception:
            pass  # a closed terminal must not hold the exit
    await self._shutdown_and_exit()
    return False


def _release_orphan_notices_with_the_tabs(self: GatewayOrchestrator) -> None:
    """Let the boot orphan sweep's notices go once the tabs that show their parents are back.

    A channel conversation's tab comes back with the channel reconciler's first complete
    pass, after the dashboard's own chats, so the release waits for ``startup_tabs_rebuilt``
    on a tracked task. The API-only server has no tabs and releases at once. So does a start
    that failed before the dashboard state existed, so the sweep can still send the owner DM
    digest. A restore that failed, and a stop before the tabs are back, release nothing: the
    runs stay untombstoned and the next start announces them.
    """
    if self.subagent_mgr is None:
        return
    state = None if self._no_dashboard else self.dashboard_state
    if state is None or state.startup_tabs_rebuilt.is_set():
        self.subagent_mgr.release_orphan_notices()
        return
    rebuilt = state.startup_tabs_rebuilt

    async def _release_once_rebuilt() -> None:
        await rebuilt.wait()
        if self.subagent_mgr is not None:
            self.subagent_mgr.release_orphan_notices()

    task = asyncio.create_task(_release_once_rebuilt())
    self._background_tasks.add(task)
    task.add_done_callback(self._background_tasks.discard)


def _start_behind_saved_chats(self: GatewayOrchestrator) -> None:
    """Start what waits for no service, right behind the barrier."""
    # Share every stdio server nobody decided about (``mcp_gateway.auto_share``);
    # the new stubs reach new chats through the live apply. A person's off and the
    # global off are kept.
    _share_task = asyncio.create_task(self._auto_share_mcp_servers())
    # Cancelled before the broker stops at exit (``_stop_mcp_broker_for_exit``).
    self._mcp_auto_share_task = _share_task
    self._background_tasks.add(_share_task)
    _share_task.add_done_callback(self._background_tasks.discard)
    # The chats are in. Move the boot heap into the permanent generation so
    # later full collections stop re-scanning it (~150k objects, a 50 ms
    # stop-the-world pass on the event loop), then turn cyclic GC back on:
    # `kirocrew gateway` imports with it off (kiro_crew._bootstrap.main).
    # O(1), and deliberately no gc.collect() first: that is a blocking pass.
    import gc

    gc.freeze()
    gc.enable()
    from kiro_crew import boot_image

    boot_image.start_is_serving()
    # A higher gen-2 threshold now, and, opt-in (KIROCREW_GC_WARM_FREEZE, off by
    # default), one more freeze once the restored tabs are in (kiro_crew.gc_tuning).
    from kiro_crew import gc_tuning

    gc_tuning.apply_threshold()
    state = None if self._no_dashboard else self.dashboard_state
    if gc_tuning.enabled() and state is not None:
        _freeze_task = asyncio.create_task(gc_tuning.freeze_when_warm(state.startup_tabs_rebuilt))
        self._background_tasks.add(_freeze_task)
        _freeze_task.add_done_callback(self._background_tasks.discard)
    # A slot fold with nothing to resume folds cold in a child process from now on.
    from kiro_crew.crew_log import slot_backfill_child

    slot_backfill_child.enable()
    # A missing wrapper can take the full pip timeout to repair, so track that work.
    # The task itself catches and logs failures.
    self._schedule_console_script_repair()
    # Size agent.session_start_concurrency ("auto" reads the host) as a tracked
    # background task: readers resolve it lazily from the same cache.
    self._schedule_session_start_sizing()
    if not self._test_mode:
        _start_coder_retention(live.snapshot() or self._cfg)
        from kiro_crew.metrics import start_app_event_drain

        start_app_event_drain()  # app usage events, past KIROCREW_READY; never raises
    # Background approval-state writes may start now.
    approval_ready = getattr(self, "_mcp_launch_approval_ready", None)
    if approval_ready is not None:
        approval_ready.set()
