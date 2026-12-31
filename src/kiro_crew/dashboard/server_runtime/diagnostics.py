"""Boot telemetry and the diagnostic recorder.

The two records a ready gateway makes of its own start (how long it took, and the
gateway-start event with its pre-computed fields), the recorder started beside the
loop stall watchdog, and the recorder's shutdown.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        DashboardState,
        current_context,
        logger,
        record_boot_to_ready,
        register_pre_exec_stop,
    )


def _kick_ready_records(state: "DashboardState", *, server: str) -> None:
    """Record this start, off the loop, now that the gateway is ready.

    The boot duration is measured here, at the moment of ready, and recorded in a worker
    thread: the first use of the metrics recorder waits for whichever thread is building
    it. Privacy-safe: the only labels are the fixed ``server``/``outcome`` enums.

    The gateway-start event's inputs are read in a worker thread too (on macOS two
    ``sysctl`` children); both reads are cached, so the event itself is built on the loop,
    where a telemetry provider is always called. ``/api/status`` reads the same two caches
    and fills them itself, off the loop, when a request arrives first.
    """
    from kiro_crew.dashboard.handlers_system import _get_owner_hash, _get_static_system_info

    duration_ms = (time.time() - state.start_time) * 1000.0

    async def _record_duration() -> None:
        await asyncio.to_thread(record_boot_to_ready, duration_ms, server=server)

    async def _record_start() -> None:
        for read in (lambda: _get_owner_hash(state), _get_static_system_info):
            try:
                await asyncio.to_thread(read)
            except Exception:
                logger.debug("a gateway-start field could not be read ahead", exc_info=True)
        _precompute_telemetry(state)

    for name, record in (("boot-to-ready", _record_duration), ("gateway-start", _record_start)):
        task = asyncio.create_task(record(), name=name)
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)


def _precompute_telemetry(state: "DashboardState") -> None:
    """Emit the gateway-start event from the two cached reads (:func:`_kick_ready_records`)."""
    from kiro_crew.dashboard.handlers_system import _get_owner_hash, _get_static_system_info

    _log = logging.getLogger(__name__)
    owner_hash = "unknown"
    try:
        owner_hash = _get_owner_hash(state)
    except Exception:
        _log.warning("Failed to pre-compute owner hash", exc_info=True)
    static_info: dict = {}
    try:
        static_info = dict(_get_static_system_info())
    except Exception:
        _log.warning("Failed to pre-compute system info", exc_info=True)

    # Backend telemetry sink (PlatformContext).  The Default TelemetryProvider's
    # record_event is a no-op, so standalone is unchanged; the companion
    # records a gateway-start event.  Best-effort — a telemetry failure never
    # blocks server startup.
    try:
        current_context().telemetry.record_event(
            "gateway_start",
            {
                "owner_id_hash": owner_hash,
                "os_type": static_info.get("os", ""),
                "arch": static_info.get("arch", ""),
            },
        )
    except Exception:
        _log.debug("telemetry.record_event(gateway_start) failed", exc_info=True)


def _register_diag_recorder_shutdown(app: web.Application) -> None:
    """Register the cleanup hook that stops the diagnostic recorder.

    Called before ``runner.setup()`` for the same reason as the watchdog hook:
    appending to ``on_cleanup`` after ``runner.setup()`` raises "Cannot modify
    frozen list". The recorder is created after setup and reached through its module
    singleton, so this resolves whatever instance boot published (and nothing,
    harmlessly, in a test that never started one). Stopping it cancels its two
    tasks, stops the GIL probe thread and removes the gc callback that probe
    installed -- a dashboard spun up repeatedly in tests would otherwise
    accumulate both.
    """

    async def _diag_recorder_shutdown(app_: web.Application) -> None:
        from kiro_crew.diag.recorder import get_recorder

        recorder = get_recorder()
        if recorder is not None:
            try:
                # Awaited, not fired and forgotten: stop() hands back the task
                # doing the off-loop finish, and cleanup returning before it runs
                # lets loop teardown drop the closing event and leave the probe
                # thread joined by nobody. Awaiting a thread yields, so this does
                # not put the join back on the loop.
                pending = recorder.stop()
                if pending is not None:
                    # Shielded: the graceful bound cancels this hook, and with it a
                    # finish still queued for a worker; left pending, it is the one
                    # the exit path's pre-exec stop gets back and waits on.
                    await asyncio.shield(pending)
            except Exception:  # noqa: BLE001 - shutdown must not raise
                logger.debug("diag recorder stop failed", exc_info=True)

    app.on_cleanup.append(_diag_recorder_shutdown)


def _start_diag_recorder(state: DashboardState) -> None:
    """Start the diagnostic recorder with the gateway's own counters as a source.

    Sits beside the watchdog because it answers the question the watchdog
    cannot: the watchdog captures the moment the loop wedges, and the adaptive
    controller samples the host every 5s into a 60-entry in-memory ring that
    dies with the process — so "what was this host doing at 21:50:44?" had no
    answer at all. The recorder writes one row every 30s to
    ``<config_dir>/diag/snapshots-<day>.jsonl`` and keeps a week.

    Deliberately NOT stashed on ``state``: ``Recorder.start`` publishes the
    instance through ``diag.recorder.get_recorder()``, the single publication
    point a future reader resolves. A second reference here would be a second
    source of truth for the same object -- and an attribute this class does not
    declare, which mypy rejects.
    """
    from kiro_crew.diag.recorder import Recorder as _DiagRecorder

    _diag_recorder = _DiagRecorder()

    def _diag_gateway_source() -> dict:
        """Gateway-owned counters for one recorder row.

        Registered here rather than read inside the recorder so that module
        keeps no dashboard import — it starts on this boot path, where an import
        cycle is fatal. Every read is an EXISTING canonical accessor
        (``state.sessions.count``, ``state.subagents.count``,
        ``inventory_gauges.read_active_monitor_loops``,
        ``resource_status.adaptive_state``), so the recorder's numbers are the
        same ones the dashboard and ``resource_status`` report rather than a
        second opinion. Each field degrades to ``None`` on its own, because a
        gauge that cannot be read must not cost the whole row.
        """
        from kiro_crew import resource_status as _rs
        from kiro_crew.metrics import inventory_gauges as _gauges

        out: dict = {}
        try:
            out["sessions"] = state.sessions.count
        except Exception:  # noqa: BLE001 - a gauge failure is a null field
            out["sessions"] = None
        try:
            out["subagents"] = state.subagents.count if state.subagents else 0
        except Exception:  # noqa: BLE001
            out["subagents"] = None
        try:
            out["live_loops"] = _gauges.read_active_monitor_loops()
        except Exception:  # noqa: BLE001
            out["live_loops"] = None
        try:
            # Crew-log reads over delta + K since boot (crew_log/read_budget.py).
            from kiro_crew.crew_log import read_budget as _read_budget

            out["crew_log_reads"] = _read_budget.snapshot()
        except Exception:  # noqa: BLE001
            out["crew_log_reads"] = None
        try:
            adaptive = _rs.adaptive_state() or {}
        except Exception:  # noqa: BLE001
            adaptive = {}
        last = adaptive.get("last_sample") or {}
        decision = adaptive.get("last") or {}
        try:
            # The same choice ``resource_status`` makes between the effective cap
            # and the ceiling, rather than a second reading of it. It answers 0
            # for "unknown", which must not reach the drop detector as a cap that
            # fell to zero — so it becomes None.
            cap = _rs.adaptive_exec_cap() or None
        except Exception:  # noqa: BLE001
            cap = None
        out.update(
            {
                # ``adaptive_cap`` is the key ``_detect_adaptive_drop`` watches,
                # so a cap that falls becomes an event rather than a number a
                # reader has to diff by hand.
                "adaptive_cap": cap,
                "adaptive_action": decision.get("action"),
                "adaptive_reason": decision.get("reason"),
                "adaptive_signals": decision.get("signals"),
                "adaptive_paused": decision.get("paused"),
                "adaptive_enabled": adaptive.get("enabled"),
                "subagents_running": last.get("running"),
                "subagents_queued": last.get("queued"),
                "controller_loop_lag_ms": last.get("loop_lag_ms"),
            }
        )
        return out

    _diag_recorder.register_source("gateway", _diag_gateway_source)
    try:
        _diag_recorder.start(asyncio.get_running_loop())
    except Exception:  # noqa: BLE001 - a diagnostic must never block the boot
        logger.warning("diag recorder failed to start", exc_info=True)
        return
    # An in-place restart's exec, and the exit after a graceful shutdown that ran
    # out of time, skip the cleanup hook above that writes the closing row; both run
    # this seam. The stop is idempotent, so the registration stays after that hook.
    register_pre_exec_stop("Diagnostic recorder", _diag_recorder.stop_before_exec)
