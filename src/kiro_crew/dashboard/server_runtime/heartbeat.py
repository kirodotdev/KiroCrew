"""The event-loop heartbeat and its off-loop stall watchdog.

The crash-dump file and exit budget the watchdog is armed with, the 5-second heartbeat
that beats it, the prior session's crash dump reported once, the healthy-boot
marker (the dashboard dispatches it once every saved chat is back, the API-only server
at ready), and the watchdog's shutdown.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        PAGING_GRACE_MAX_SECS_MACOS,
        DashboardState,
        LoopStallWatchdog,
        LowBatteryNotifier,
        TreeHold,
        attribute_dump,
        boot_start,
        cautious_boot,
        claim_dump_notification,
        data_home,
        describe,
        dump_age_seconds,
        dump_fired_at,
        dump_replay_lines,
        host_memory_stalled,
        hosted_by_desktop,
        load_loop_stall_exit_after,
        logger,
        newest_dump_with_stacks,
        open_dump_file,
        platform_compat,
        read_loop_pageins_under_pressure,
        read_process_pagefaults_under_pressure,
        record_healthy_boot,
        register_pre_exec_stop,
        resolve_loop_stall_exit_after,
        rotate_dumps,
        shutdown_event,
        sweep_stale_dumps,
        watchdog_reasons,
    )


def _register_watchdog_shutdown(app: web.Application, state: DashboardState) -> None:
    """Register the cleanup hook that stops the loop stall watchdog.

    Called before ``runner.setup()`` freezes the app's signal lists (appending
    after setup raises "Cannot modify frozen list"). The watchdog itself is
    created after ``runner.setup()`` and stored on ``state._loop_watchdog``; this
    hook only fires at shutdown — long after that assignment — so the lazy
    ``getattr`` always resolves it.
    """

    async def _watchdog_shutdown(app_: web.Application) -> None:
        wd = getattr(state, "_loop_watchdog", None)
        if wd is not None:
            wd.stop()

    app.on_cleanup.append(_watchdog_shutdown)


async def _open_loop_watchdog(_launch_environment: dict[str, str]) -> LoopStallWatchdog:
    """The loop stall watchdog, armed with a fresh crash-dump file and its exit budget.

    Crash-dump discoverability: route dumps to a dedicated file under
    ~/.kiro/crew/logs/crash-dumps/ so they are findable via `kirocrew doctor`
    and startup warnings, rather than buried in interleaved stderr/journal.
    Crash-dump hygiene: sweep header-only dumps left by prior sessions that
    exited cleanly (every startup pre-creates one for faulthandler's fd), THEN
    rotate. Sweeping first keeps empty startup files from aging real stall
    dumps out of the rotation window.
    """
    from kiro_crew.dashboard.crash_marks import crashed_boot_id
    from kiro_crew.session_memory_guard_hold import fresh_lines

    # Before the sweep: a clean dump it removes can be the one that says the last
    # gateway's exit was orderly (read again by the boot orphan sweep).
    await asyncio.to_thread(crashed_boot_id)
    await asyncio.to_thread(sweep_stale_dumps)
    await asyncio.to_thread(rotate_dumps)
    _dump_file = await asyncio.to_thread(open_dump_file)
    # exit_after is configurable because the right budget is host-dependent: a
    # gateway doing heavy subprocess work (long builds, test suites, bursts of
    # child reaping) can wedge the loop briefly without being genuinely dead,
    # and a hard-coded 25s turned those into hard exits that lost in-flight
    # work. The default is unchanged; the loader clamps the range.
    try:
        _exit_after = float(load_loop_stall_exit_after(_launch_environment))
    except Exception:
        logger.debug("loop-stall exit budget config unavailable; using default", exc_info=True)
        # Config failure must not erase the managed-service grace that protects
        # the process while its config filesystem is itself under pressure.
        _exit_after = float(resolve_loop_stall_exit_after(environ=_launch_environment))
    # The desktop app's own liveness probe waits for about five minutes at most, and for
    # about one where it cannot read the stall deadline, so a gateway it hosts keeps
    # the exact alarm through a host memory stall too.
    desktop_hosted = hosted_by_desktop()
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        # Loaded here, on the loop, so the watchdog thread never imports it mid-stall.
        from kiro_crew.dashboard import loop_watchdog_fabric  # noqa: F401,PLC0415 -- on only

    # Through a host memory stall the watchdog asks the memory guard, off the loop,
    # to stop trees before it exits, and writes why it held or exited
    # (rfc-host-memory-guard.md §4.7).
    _reasons_path = await asyncio.to_thread(watchdog_reasons.reasons_path)
    tree_hold = TreeHold(lines=fresh_lines)

    def _reasons(record: dict[str, object]) -> bool:
        return watchdog_reasons.append(record, _reasons_path)

    # On macOS the Linux per-thread major-fault reader returns None, so the
    # paging deferral never fires. Swap in the process-wide page-in reader
    # (gated on memory pressure) with a shorter grace cap, since that signal
    # cannot attribute paging to the loop thread specifically.
    if platform_compat.IS_MACOS:
        watchdog = LoopStallWatchdog(
            dump_file=_dump_file,
            exit_after=_exit_after,
            loop_major_faults=read_loop_pageins_under_pressure,
            paging_grace_max=PAGING_GRACE_MAX_SECS_MACOS,
            desktop_hosted=desktop_hosted,
            host_stalled=host_memory_stalled,
            tree_hold=tree_hold,
            reasons=_reasons,
        )
    elif platform_compat.IS_WINDOWS and runtime_fabric_on():
        # Windows has no per-thread fault count either: the process's page faults,
        # counted only while the host is short of memory or commit. Only with the
        # runtime fabric preview on; off, Windows takes main's branch below.
        watchdog = LoopStallWatchdog(
            dump_file=_dump_file,
            exit_after=_exit_after,
            loop_major_faults=read_process_pagefaults_under_pressure,
            desktop_hosted=desktop_hosted,
            host_stalled=host_memory_stalled,
            tree_hold=tree_hold,
            reasons=_reasons,
        )
    else:
        watchdog = LoopStallWatchdog(
            dump_file=_dump_file,
            exit_after=_exit_after,
            desktop_hosted=desktop_hosted,
            host_stalled=host_memory_stalled,
            tree_hold=tree_hold,
            reasons=_reasons,
        )

    async def _stop_before_exec() -> None:
        # An in-place restart can exec right after a recovered stall, before
        # the daemon thread's next poll drops the loop-thread block; stopping
        # the watchdog drops it so the successor does not read a crash.
        await asyncio.to_thread(watchdog.stop)

    register_pre_exec_stop("Loop stall watchdog", _stop_before_exec)
    return watchdog


def _start_loop_heartbeat(
    state: DashboardState,
    _loop_watchdog: LoopStallWatchdog,
    _heap_trim_maintainer: platform_compat.HeapTrimMaintainer,
) -> asyncio.Task[None]:
    """Start the event-loop heartbeat that beats *_loop_watchdog*; return its task.

    Event-loop heartbeat: proves the asyncio loop is live (the off-loop /proc
    sampler can't — it runs in a subprocess). Sleeps 5s, then logs actual
    elapsed. If the loop wedges (e.g. a coroutine blocks it), this task can't
    be scheduled, so the log goes SILENT during the stall and the first tick
    after recovery reports a lag >> 5s — that gap IS the wedge, measured.

    The heartbeat also "beats" an off-loop stall watchdog (a daemon thread).
    The recovery-lag log above only fires if the loop EVER recovers; when it
    wedges permanently the log just goes silent. The watchdog runs on its own
    thread — unaffected by a loop thread blocked in a syscall — and dumps all
    thread stacks via faulthandler once the heartbeat stops beating, so the
    stuck frame lands in the log automatically instead of leaving us to sample
    the PID by hand. The beat is withheld once the loop's default executor has
    left a no-op unrun for ``EXECUTOR_STALL_SECS``
    (``LoopStallWatchdog.default_executor_live``), so a wedged pool takes the
    same path as a wedged loop.
    """

    async def _loop_heartbeat() -> None:
        # 5s (not 10s) so the watchdog's dump-then-exit alarm is re-armed at a
        # finer resolution. The alarm fires exit_after seconds after the LAST
        # beat, so the real silence the gateway tolerates before the exit is
        # ``exit_after - (time since last beat)`` — i.e. up to one interval less
        # than exit_after. A 5s interval keeps that worst case at ~20s (vs ~15s
        # at 10s), so genuinely-recoverable 15-20s stalls are less likely to be
        # ended while still landing well under the Electron probe's kill window.
        # The alarm pauses while the host sleeps and the lag is read on
        # ``platform_compat.awake_now``, which a sleep does not advance on any
        # platform (Windows' ``time.monotonic`` counts one), so a laptop resume
        # is neither silence to the watchdog nor lag here.
        from kiro_crew.config import live
        from kiro_crew.config.service_sections import normalize_low_battery_pct
        from kiro_crew.dashboard.handlers import config_pending
        from kiro_crew.edition_locks import runtime_fabric_on

        interval = 5.0
        battery: LowBatteryNotifier | None = None
        while True:
            if runtime_fabric_on():
                from kiro_crew.poll_clock_fabric import next_look  # noqa: PLC0415 -- on only

                interval = next_look(5.0)
            t0 = platform_compat.awake_now()
            await asyncio.sleep(interval)
            lag = platform_compat.awake_now() - t0 - interval
            # Claimed before beat(): check() holds its own capture flag until a beat.
            capture_lag = _loop_watchdog.claim_lag_enrichment(lag)
            # Beat only while the default executor still runs work: when its
            # workers are all wedged, every to_thread call stops with this loop live.
            if _loop_watchdog.default_executor_live(asyncio.get_running_loop()):
                _loop_watchdog.beat()
                # The loop is back from a silence the watchdog held: tell its records.
                if _loop_watchdog.take_reasons_pending():
                    _spawn_watchdog_reasons(state)
            # Resource-pressure notifications ride the heartbeat cadence
            # rather than owning a task: the notifier self-gates to its own
            # sample interval, never raises, and off-loads its synchronous
            # probe to a worker thread so a slow config filesystem cannot
            # block the loop this heartbeat exists to watch. After the lag
            # read so the await can't register as loop lag.
            await state.resource_pressure_notifier.maybe_sample()
            # A hand-edited sealed keystone file going pending raises one bell
            # note; same contract as above (self-gated, bounded, never raises).
            await config_pending.sync_pending_notes(state, t0)
            # The opt-in weekly repeated-failures note: one clock read here,
            # the check itself runs in a task and a worker thread of its own.
            state.repeated_failures_notifier.maybe_check(state)
            # The opt-in low-battery note: built on the first beat that finds it on,
            # then the same contract as above, once a minute.
            if battery is None:
                try:
                    cfg = live.snapshot()
                    pct = None if cfg is None else cfg.power.low_battery_pct
                    if normalize_low_battery_pct(pct) > 0:
                        # Deferred: with the note off nothing of it loads
                        # (no-new-work-on-gateway-boot-path).
                        from kiro_crew.dashboard import low_battery_notice

                        battery = low_battery_notice.LowBatteryNotifier()
                except Exception:
                    logger.debug("low-battery note not built", exc_info=True)
            if battery is not None:
                battery.maybe_check(state)
            released = await _heap_trim_maintainer.maybe_trim()
            if released >= platform_compat.HEAP_TRIM_LOG_THRESHOLD_BYTES:
                logger.info(
                    "Gateway heap trim returned %.0f MiB to the OS",
                    released / (1024 * 1024),
                )
            if lag > 1.0:
                logger.warning("event-loop heartbeat: lag %.1fs (loop was blocked)", lag)
            else:
                # Healthy ticks are DEBUG: at the default WARNING level the loop
                # stays silent unless it actually wedges (the tripwire), and we
                # don't emit ~8.6k INFO lines/day when DEBUG is enabled.
                logger.debug("event-loop heartbeat ok (lag %.2fs)", lag)
            if capture_lag:
                # Bounded like the probes above so a busy executor cannot starve
                # beat(); shielded so the capture still clears its in-flight flag.
                try:
                    capture = asyncio.get_running_loop().run_in_executor(
                        None, _loop_watchdog.log_lag_enrichment, lag
                    )
                    await asyncio.wait_for(asyncio.shield(capture), 2.0)
                except Exception:
                    logger.debug("heartbeat lag capture not awaited", exc_info=True)

    def _heartbeat_done(task: "asyncio.Task") -> None:  # type: ignore[type-arg]
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("event-loop heartbeat task exited unexpectedly", exc_info=exc)

    _hb = asyncio.create_task(_loop_heartbeat())
    _hb.add_done_callback(_heartbeat_done)
    return _hb


async def _report_prior_crash_dump(state: DashboardState) -> None:
    """Report, once, the newest crash dump a previous gateway session left behind.

    The armed dump-then-exit path (exit_after=25s) writes ONLY to the dedicated
    file — not stderr/journal — because faulthandler.dump_traceback_later targets
    a single fd. To ensure journal-only operators (containers) still see the stacks,
    we replay the dump content into the logger on next startup.
    """
    _prior_dump = await asyncio.to_thread(newest_dump_with_stacks)
    if _prior_dump is not None:
        _age_h = await asyncio.to_thread(dump_age_seconds, _prior_dump) / 3600
        # One stall is reported once, on the first start after it, across every
        # surface below. A dump stays on disk for a week and is re-detected on
        # every start, so an unclaimed warning-and-replay prints the same thread
        # stacks at every boot for that week — and a reader cannot tell that log
        # from a gateway wedging right now, which is the only reason to print it
        # at all. The claim is the same idempotency key the notification uses, so
        # the log line, the replay and the notification agree on what has already
        # been reported; the dump stays on disk for `kirocrew doctor` to show on
        # demand.
        if _age_h < 168 and await asyncio.to_thread(claim_dump_notification, _prior_dump):
            # Attributed first: whether the host stopped running the gateway
            # decides how both the log line and the notification describe it.
            try:
                _attribution = await asyncio.to_thread(attribute_dump, _prior_dump, data_home())
                _attr_lines = describe(_attribution)
                _host_pause = _attribution.host_pause_secs
            except Exception:
                logger.debug("stall attribution for notification failed", exc_info=True)
                _attr_lines, _host_pause = [], None
            # The file is named for when that gateway started; when it fired
            # is its last write.
            try:
                _fired = await asyncio.to_thread(dump_fired_at, _prior_dump)
            except OSError:
                _fired = "unknown"
            logger.warning(
                "Warning: Prior loop-stall crash dump found: %s (fired %s, %.1f hours ago%s). "
                "Run `kirocrew doctor` for details.",
                _prior_dump,
                _fired,
                _age_h,
                (
                    f"; its alarm fired {_host_pause:.0f}s late, so the host had stopped "
                    "running the gateway: a host-wide pause, not a gateway stall"
                    if _host_pause is not None
                    else ""
                ),
            )
            # Replay stack content to journal so container/journal-only operators
            # can see it without accessing the file system.
            _replay_lines, _truncated = await asyncio.to_thread(dump_replay_lines, _prior_dump)
            if _replay_lines:
                _replay_body = "\n".join(_replay_lines)
                if _truncated:
                    _replay_body += "\n  [truncated — full dump at above path]"
                logger.warning("Replaying prior crash dump stacks:\n%s", _replay_body)
            # A log line is not enough. This dump means the previous gateway
            # exited by hard-exit: no `finally` ran, nothing was flushed, and any
            # turn in flight lost work that was written but not yet committed.
            # The user needs to know that happened rather than discovering a
            # monitoring loop had silently stopped hours earlier.
            # Say who the loop was working for, from the same evidence the
            # doctor reads, so the person restarting knows which job to look
            # at without opening the dump.
            _what = (
                "The host stopped running the previous gateway, and its stall alarm ended it"
                if _host_pause is not None
                else "The previous gateway stopped responding and exited"
            )
            try:
                state.notify(
                    "heartbeat",
                    (
                        "Warning: Gateway restarted after a host-wide pause"
                        if _host_pause is not None
                        else "Warning: Gateway restarted after an event-loop stall"
                    ),
                    (
                        f"{_what} "
                        f"{_age_h:.1f}h ago, then restarted. Work in flight at "
                        f"that moment was interrupted and not saved. "
                        + ("".join(f"{ln}. " for ln in _attr_lines))
                        + f"Thread stacks: {_prior_dump}"
                    ),
                    meta={"url": "/settings", "dump": str(_prior_dump)},
                )
            except Exception:
                logger.debug("stall-exit notification failed", exc_info=True)


def _spawn_watchdog_reasons(state: DashboardState) -> None:
    """Tell the loop watchdog's pending reason records once, in a tracked task.

    At boot that is the exit that ended the previous gateway; after a held silence,
    the trees the guard stopped meanwhile (``watchdog_reasons.deliver``).
    """
    task = asyncio.create_task(watchdog_reasons.deliver(state), name="watchdog-reasons")
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


def _dispatch_healthy_boot_marker(
    state: DashboardState, *, after: asyncio.Task[None] | None = None
) -> None:
    """Write the healthy-boot marker without holding the start behind it.

    Dispatched rather than awaited. The data home can be on network storage, and
    a stalled mount would hold whoever waited for the write. In the API-only
    server that is the ``KIROCREW_READY`` line, which follows the return of the
    function that calls this, and a supervisor waiting on that line respawns
    straight into the same hang. Everything the marker is for belongs to the
    NEXT boot, so nothing here needs it to have landed.

    Tracked in ``state._background_tasks`` so the task is not collected
    mid-write and shutdown can see it.

    The apps' backends are part of the battery the marker says got away, so it is
    written once they have started, and once *after*, the dashboard's boot MCP probe, is
    over: it starts a child per configured server. ``asyncio.wait`` never raises.
    """

    async def _record() -> None:
        if after is not None:
            await asyncio.wait({after})
        if await boot_start.wait_until_all_started() and not shutdown_event.is_set():
            cautious_boot.battery_started()
            await asyncio.to_thread(record_healthy_boot)

    task = asyncio.create_task(_record(), name="healthy-boot-marker")
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
